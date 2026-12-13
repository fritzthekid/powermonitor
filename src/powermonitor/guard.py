"""Power guard for aletheia (issue 03): state machine MAINS -> BATTERY -> CRITICAL. Pure logic.

Fed one sample per interval: (bus_v, current_ma) from the UPS HAT's INA219, or None for a read error.
The INA219 measures battery current (schematic, docs/UPS-HAT-REFERENCE.md): positive = charging,
negative = the Pi runs from the battery. On mains with a full battery it reads a small positive float
current (+8..+40 mA measured), so "on battery" needs a clearly negative current.

Thresholds marked PROVISIONAL depend on measurements from issue 02 and are configuration
(deploy/aletheia/guard.toml) until real data replaces them.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from datetime import datetime

MAINS, BATTERY, CRITICAL = "MAINS", "BATTERY", "CRITICAL"
TIME_FMT = "%Y-%m-%d %H:%M:%S"

# Plausibility limits in real units (after the shunt correction). Charging ≈ 2 A at most, the Pi < 1 A.
MIN_BUS_V, MAX_BUS_V = 0.0, 12.0
MAX_ABS_CURRENT_MA = 3200.0

# HY2120-OB over-discharge detection 2.80 V/cell = 5.60 V for the 2S pack (datasheet); charger CV 8.4 V
CUTOFF_V = 5.6
FULL_V = 8.4


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    interval_s: float = 2.0
    loss_samples: int = 3  # N: consecutive "on battery" samples before POWER_LOSS
    return_samples: int = 3  # M: consecutive "mains" samples before POWER_RETURN
    low_samples: int = 3  # K: consecutive samples below shutdown_v before shutdown
    error_samples: int = 10  # E: consecutive read errors before SENSOR_ERROR
    battery_below_ma: float = -10.0  # PROVISIONAL: on battery when current < this
    mains_above_ma: float = -2.0  # PROVISIONAL: on mains when current > this (hysteresis gap)
    shutdown_v: float = 6.6  # PROVISIONAL: measured value from the discharge run replaces it
    heartbeat_s: float = 60.0  # 0 = no heartbeat
    status_interval_s: float = 0.0  # STATUS line this often (liveness in the cloud, issue #6 AC5); 0 = off
    dry_run: bool = True  # log the shutdown, do not call it
    shunt_ohm: float = 0.1  # real shunt; 0.1 = vendor scaling. Currents and thresholds are in real mA
    # issue #5: READING line only on change (0 = off), cloud upload of the day files
    reading_v_step: float = 0.0  # log a READING when bus_v moved this much since the last logged value
    reading_ma_step: float = 0.0  # ... or current_ma moved this much
    cloud_url: str = ""  # Nextcloud base URL; empty = no upload
    cloud_user: str = ""
    cloud_dir: str = "voltage-log"
    cloud_password_file: str = "/etc/powermonitor/cloud.env"  # line APP_PASSWORD=...; env APP_PASSWORD wins
    upload_interval_s: float = 300.0  # upload at least this often (and right after every event)
    keep_days: int = 7  # delete uploaded local day files older than this


def load_config(text: str) -> Config:
    """Parse and validate guard.toml. Unknown keys, wrong types and bad values raise ConfigError."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"not valid TOML: {e}") from e
    known = {f.name: f for f in fields(Config)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ConfigError(f"unknown keys: {', '.join(unknown)}")
    values = {}
    for name, value in data.items():
        default = known[name].default
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, str):
            ok = isinstance(value, str)
        elif isinstance(default, int):
            ok = isinstance(value, int) and not isinstance(value, bool)
        else:
            ok = isinstance(value, int | float) and not isinstance(value, bool)
        if not ok:
            raise ConfigError(f"{name}: expected {type(default).__name__}, got {value!r}")
        values[name] = float(value) if isinstance(default, float) else value
    cfg = Config(**values)
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    problems = []
    if cfg.interval_s <= 0:
        problems.append("interval_s must be > 0")
    for name in ("loss_samples", "return_samples", "low_samples", "error_samples"):
        if getattr(cfg, name) < 1:
            problems.append(f"{name} must be >= 1")
    if not 0 < cfg.shunt_ohm <= 1:
        problems.append("shunt_ohm must be > 0 and <= 1")
    if cfg.heartbeat_s < 0:
        problems.append("heartbeat_s must be >= 0")
    if cfg.status_interval_s != 0 and cfg.status_interval_s < 60:
        problems.append("status_interval_s must be 0 (off) or >= 60")
    if not cfg.battery_below_ma < 0:
        problems.append("battery_below_ma must be negative (negative current = discharging)")
    if not cfg.battery_below_ma < cfg.mains_above_ma:
        problems.append("battery_below_ma must be below mains_above_ma (hysteresis)")
    if cfg.reading_v_step < 0 or cfg.reading_ma_step < 0:
        problems.append("reading_v_step and reading_ma_step must be >= 0 (0 = off)")
    if cfg.upload_interval_s <= 0:
        problems.append("upload_interval_s must be > 0")
    if cfg.keep_days < 1:
        problems.append("keep_days must be >= 1")
    if cfg.cloud_url and not (cfg.cloud_url.startswith("https://") and cfg.cloud_user):
        problems.append("cloud_url must start with https:// and needs cloud_user")
    if not CUTOFF_V < cfg.shutdown_v < FULL_V:
        problems.append(f"shutdown_v must be above the HAT cut-off {CUTOFF_V} V and below {FULL_V} V")
    if problems:
        raise ConfigError("; ".join(problems))


def fmt_time(t: datetime) -> str:
    return t.strftime(TIME_FMT)


def format_event(kind: str, wall: datetime, synced: bool, **kv) -> str:
    """'YYYY-MM-DD HH:MM:SS KIND key=value ... time_synced=yes|no'; datetimes in quotes."""
    parts = [fmt_time(wall), kind]
    for k, v in kv.items():
        if isinstance(v, datetime):
            v = f'"{fmt_time(v)}"'
        elif isinstance(v, float):
            v = f"{v:.3f}".rstrip("0").rstrip(".")
        parts.append(f"{k}={v}")
    parts.append(f"time_synced={'yes' if synced else 'no'}")
    return " ".join(parts)


@dataclass
class Result:
    events: list[tuple[str, dict]] = field(default_factory=list)
    shutdown: bool = False  # True exactly once per guard: the caller shuts down (unless dry run)


def plausible(sample) -> bool:
    bus_v, current_ma = sample
    return MIN_BUS_V <= bus_v <= MAX_BUS_V and abs(current_ma) <= MAX_ABS_CURRENT_MA


class Guard:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = MAINS  # assumed at start; a start on battery gives POWER_LOSS after N samples
        self.loss_n = 0
        self.loss_first: tuple[float, datetime] | None = None
        self.return_n = 0
        self.return_first: tuple[float, datetime] | None = None
        self.outage_start: tuple[float, datetime] | None = None
        self.low_n = 0
        self.errors = 0
        self.sensor_failed = False
        self.shutdown_requested = False
        self.last_heartbeat: float | None = None
        self.last_status: float | None = None  # start of the guard, then the last periodic STATUS
        self.last_sample = None
        self.logged: tuple[float, float] | None = None  # values of the last line that carried a reading

    def step(self, mono: float, wall: datetime, sample) -> Result:
        """One sample: (bus_v, current_ma) or None for a read error. mono = monotonic seconds."""
        r = Result()
        if sample is None or not plausible(sample):
            self._error(r, "read error" if sample is None else "implausible")
        else:
            self._sample(r, mono, wall, sample)
            self._reading(r, sample)
        self._heartbeat(r, mono)
        self._periodic_status(r, mono)
        return r

    def _periodic_status(self, r: Result, mono: float) -> None:
        """STATUS every status_interval_s from the start, whatever else was logged (issue #6 AC5).
        A STATUS on request (SIGUSR1) does not shift the rhythm."""
        if self.cfg.status_interval_s <= 0:
            return
        if self.last_status is None:
            self.last_status = mono
            return
        if mono - self.last_status < self.cfg.status_interval_s - self.cfg.interval_s / 2:
            return
        self.last_status = mono
        r.events.append(self.status())

    def _reading(self, r: Result, sample) -> None:
        """READING only when a value changed enough since the last logged one (issue #5).
        Event lines carry the values too, so they count as logged."""
        if any("bus_v" in kv for _, kv in r.events):
            self.logged = sample
            return
        if not (self.cfg.reading_v_step or self.cfg.reading_ma_step):
            return
        bus_v, current_ma = sample
        if self.logged is not None:
            dv, di = abs(bus_v - self.logged[0]), abs(current_ma - self.logged[1])
            v_moved = self.cfg.reading_v_step and dv >= self.cfg.reading_v_step - 1e-9
            i_moved = self.cfg.reading_ma_step and di >= self.cfg.reading_ma_step - 1e-9
            if not (v_moved or i_moved):
                return
        self.logged = sample
        r.events.append(("READING", {"state": self.state, "bus_v": bus_v, "current_ma": current_ma}))

    def status(self) -> tuple[str, dict]:
        """Current status on request (SIGUSR1), whatever changed or not."""
        kv = {"state": self.state}
        if self.last_sample is not None and not self.sensor_failed:
            kv["bus_v"], kv["current_ma"] = self.last_sample
            self.logged = self.last_sample
        kv["errors"] = self.errors
        return "STATUS", kv

    def _error(self, r: Result, reason: str) -> None:
        self.errors += 1
        if self.errors == self.cfg.error_samples:
            self.sensor_failed = True
            r.events.append(("SENSOR_ERROR", {"count": self.errors, "reason": reason.replace(" ", "_")}))

    def _sample(self, r: Result, mono: float, wall: datetime, sample) -> None:
        bus_v, current_ma = sample
        self.last_sample = sample
        if self.sensor_failed:
            r.events.append(("SENSOR_OK", {"after_errors": self.errors}))
            self.sensor_failed = False
        self.errors = 0
        on_battery = current_ma < self.cfg.battery_below_ma
        on_mains = current_ma > self.cfg.mains_above_ma

        if self.state == MAINS:
            if on_battery:
                self.loss_n += 1
                self.loss_first = self.loss_first or (mono, wall)
            else:
                self.loss_n, self.loss_first = 0, None
            if self.loss_n >= self.cfg.loss_samples:
                self.state = BATTERY
                self.outage_start = self.loss_first
                self.loss_n, self.loss_first, self.low_n = 0, None, 0
                r.events.append(
                    ("POWER_LOSS", {"since": self.outage_start[1], "bus_v": bus_v, "current_ma": current_ma})
                )
            return

        # BATTERY or CRITICAL
        if on_mains:
            self.return_n += 1
            self.return_first = self.return_first or (mono, wall)
        else:
            self.return_n, self.return_first = 0, None
        if self.return_n >= self.cfg.return_samples:
            start_mono, start_wall = self.outage_start
            outage = self.return_first[0] - start_mono  # monotonic: immune to NTP clock steps
            r.events.append(
                (
                    "POWER_RETURN",
                    {
                        "since": start_wall,
                        "outage_s": round(outage),
                        "bus_v": bus_v,
                        "current_ma": current_ma,
                    },
                )
            )
            self.state = MAINS
            self.return_n, self.return_first, self.outage_start, self.low_n = 0, None, None, 0
            return

        if self.state == BATTERY:
            self.low_n = self.low_n + 1 if bus_v < self.cfg.shutdown_v else 0
            if self.low_n >= self.cfg.low_samples:
                self.state = CRITICAL
                r.events.append(
                    (
                        "LOW_BATTERY_SHUTDOWN",
                        {
                            "bus_v": bus_v,
                            "shutdown_v": self.cfg.shutdown_v,
                            "dry_run": "yes" if self.cfg.dry_run else "no",
                        },
                    )
                )
                if not self.shutdown_requested:
                    self.shutdown_requested = True
                    r.shutdown = True

    def _heartbeat(self, r: Result, mono: float) -> None:
        if self.cfg.heartbeat_s <= 0:
            return
        # half an interval of tolerance: sample times jitter on the slow Pi (otherwise 62 s instead of 60 s)
        due = self.cfg.heartbeat_s - self.cfg.interval_s / 2
        if self.last_heartbeat is not None and mono - self.last_heartbeat < due:
            return
        self.last_heartbeat = mono
        kv = {"state": self.state}
        if self.last_sample is not None and not self.sensor_failed:
            kv["bus_v"], kv["current_ma"] = self.last_sample
        else:
            kv["sensor"] = "failed" if self.sensor_failed else "none"
        r.events.append(("HEARTBEAT", kv))


# --- unclean-boot detection (AC8) ----------------------------------------------------------------

CLEAN_LAST = {"STOP", "LOW_BATTERY_SHUTDOWN"}


def previous_run(lines: list[str], boot_id: str) -> tuple[str, dict] | None:
    """Look at the end of the previous run's log. None if it ended cleanly (or there is no log).
    Otherwise UNCLEAN_BOOT (different boot: power was lost or the Pi crashed) or UNCLEAN_RESTART
    (same boot: only the guard process died)."""
    lines = [line for line in lines if line.strip() and not line.startswith("#")]
    if not lines:
        return None
    last = lines[-1].split()
    if len(last) < 3:
        return None
    if last[2] in CLEAN_LAST:
        return None
    last_time = datetime.strptime(f"{last[0]} {last[1]}", TIME_FMT)
    prev_boot = next((x[8:] for x in last if x.startswith("boot_id=")), None)  # alive line carries it
    for line in reversed(lines if prev_boot is None else []):
        p = line.split()
        if len(p) > 2 and p[2] == "START":
            prev_boot = next((x[8:] for x in p if x.startswith("boot_id=")), None)
            break
    kind = "UNCLEAN_RESTART" if prev_boot == boot_id else "UNCLEAN_BOOT"
    return kind, {"last_heartbeat": last_time, "last_kind": last[2]}
