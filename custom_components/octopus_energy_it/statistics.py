"""Long-term statistics with the real reading dates.

Meter readings reach the API days after the energy was used, so an entity
state changes on the day of the poll, not of the consumption. To give the
Energy dashboard the right days, the cumulative readings are imported as
external statistics: the consumption between two readings is booked at the
start of the period it belongs to (local midnight of the earlier reading).

Charging sessions of EVs and chargers are imported the same way, as hourly
rows: smart and boost kWh, and an estimated Intelligent Octopus saving.

Imports are incremental and idempotent: only periods after the last stored
statistic are written, continuing from its ``sum``. The daily consumption
series also write their latest days again when Octopus corrects them, and the
cost is written whole once, when it passes from the readings to the daily
consumption. Home Assistant updates, rather than duplicates, a statistic
written again for the same start.

The series made of register readings continue from the last reading they
used, not from a day: its value is the ``state`` of the last row. Whatever
the register gained since then is booked, also when the readings between
are not in the answer any more (only the latest few are read).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import itertools
import logging
import math
import re
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .bills import previous_year_months
from .const import DOMAIN
from .data_processor import product_valid_at
from .memory import EntryMemory
from .tariff_comparison import is_indexed as _is_indexed
from .util import parse_utc

_LOGGER = logging.getLogger(__name__)

ELECTRICITY = "electricity_consumption"
ELECTRICITY_COST = "electricity_cost"
GAS = "gas_consumption"
SMART_CHARGING = "smart_charging"
BOOST_CHARGING = "boost_charging"
SMART_CHARGING_SAVING = "smart_charging_saving"
ELECTRICITY_BANDS = {
    "F1": "electricity_consumption_f1",
    "F2": "electricity_consumption_f2",
    "F3": "electricity_consumption_f3",
}
BILLED = {
    "electricity": ("electricity_billed_consumption", "electricity_billed_cost"),
    "gas": ("gas_billed_consumption", "gas_billed_cost"),
}
# Units of the billed consumption: Octopus bills gas in standard cubic metres
# (Smc), which Home Assistant has no unit for; they are stored as m³.
PREVIOUS_YEAR = "_previous_year"
_BILLED_UNITS = {"electricity": ("kWh", "energy"), "gas": ("m³", "volume")}

_NAMES = {
    ELECTRICITY: "Octopus {account} electricity consumption",
    ELECTRICITY_COST: "Octopus {account} electricity cost",
    GAS: "Octopus {account} gas consumption",
    SMART_CHARGING: "Octopus {account} smart charging",
    BOOST_CHARGING: "Octopus {account} boost charging",
    SMART_CHARGING_SAVING: "Octopus {account} estimated smart charging saving",
    "electricity_consumption_f1": "Octopus {account} electricity consumption F1",
    "electricity_consumption_f2": "Octopus {account} electricity consumption F2",
    "electricity_consumption_f3": "Octopus {account} electricity consumption F3",
    "electricity_billed_consumption": "Octopus {account} billed electricity consumption",
    "electricity_billed_cost": "Octopus {account} billed electricity cost",
    "gas_billed_consumption": "Octopus {account} billed gas consumption",
    "gas_billed_cost": "Octopus {account} billed gas cost",
    "electricity_billed_consumption_previous_year": (
        "Octopus {account} billed electricity consumption, previous year"
    ),
    "electricity_billed_cost_previous_year": (
        "Octopus {account} billed electricity cost, previous year"
    ),
    "gas_billed_consumption_previous_year": (
        "Octopus {account} billed gas consumption, previous year"
    ),
    "gas_billed_cost_previous_year": "Octopus {account} billed gas cost, previous year",
}

# Session types of SmartFlexChargingSession.type
_SESSION_TYPES = {SMART_CHARGING: "SMART", BOOST_CHARGING: "BOOST"}

_HOUR = timedelta(hours=1)
# Start of the row "before the first one" of a series that begins at zero.
_BEFORE_ALL = datetime.min.replace(tzinfo=UTC)
# Section of the entry memory: statistic ID -> register of its last row.
_REGISTERS = "registers"
# Section of the entry memory: statistic IDs of the cost series that the
# recorder holds as written from the daily consumption.
_DAILY_COSTS = "daily_costs"
_UNKNOWN = object()
# Series whose cursor is remembered: an account has about ten.
MAX_SERIES = 200
# No charge lasts a week: a longer session has a wrong start, and its energy
# is spread over its last week.
MAX_SESSION = timedelta(days=7)
# The most a register can gain in a day (kWh, m³): far above any home or
# small business, far below a wrong reading. More than that is not booked:
# a statistic cannot be taken back, and one wrong value would otherwise be
# the base of the next difference.
MAX_DAILY = {"kWh": 2000.0, "m³": 1000.0}
# Octopus reads the latest days of the daily consumption again, because a
# day can be published late or corrected: the rows of the daily series this
# far back from the last one are written again when they changed.
DAILY_REWRITE = timedelta(days=15)
# A day before this is a wrong answer.
_EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
# Two sums closer than this are the same: sums are stored with 4 decimals.
_SAME_SUM = 1e-3
# A reading dated later than this from now is wrong.
MAX_READING_AHEAD = timedelta(days=1)


@dataclass(frozen=True)
class Cursor:
    """Last stored statistic of a series: its start and cumulative sum.

    A series of register readings also keeps the last reading it used:
    *value*, and *read_at* while Home Assistant runs (the recorder stores
    the value as the row's state, but not the time of the reading).
    """

    start: datetime | None = None
    sum: float = 0.0
    value: float | None = None
    read_at: datetime | None = None


def _object_id(value: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")


def statistic_id(account_number: str, kind: str) -> str:
    """Return the external statistic ID, e.g. ``octopus_energy_it:a_1234_gas_consumption``."""
    return f"{DOMAIN}:{_object_id(account_number)}_{kind}"


def device_series(account_number: str, device_id: str) -> str:
    """Return the series prefix of a device, used in place of an account number."""
    return f"{_object_id(account_number)}_{_object_id(device_id)}"


def _floor_hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def session_hours(
    sessions: Iterable[dict[str, Any]],
    session_type: str,
    after: datetime | None,
    *,
    now: datetime | None = None,
    imported_until: datetime | None = None,
) -> dict[datetime, float]:
    """Spread the kWh of finished sessions over the UTC hours they lasted.

    Only sessions of *session_type* that ended and are not already stored
    count. A session is stored if it ended by *imported_until* (the end of
    the last session imported in this run of Home Assistant); when that is
    unknown, if its last hour is not after *after*. Each session's energy is
    split in proportion to its overlap with every hour. The share of a new
    session that falls on or before *after* (already written) moves to the
    first free hour, so no energy is lost.
    """
    now = now or dt_util.utcnow()
    hours: dict[datetime, float] = defaultdict(float)
    for session in sessions:
        if session.get("type") != session_type:
            continue
        start = dt_util.parse_datetime(session.get("start") or "")
        end = dt_util.parse_datetime(session.get("end") or "")
        energy = session.get("energy_kwh")
        if start is None or end is None or energy is None or end > now:
            continue
        start, end = dt_util.as_utc(start), dt_util.as_utc(end)
        # One step per hour follows: a wrong start must not make millions.
        # The energy is kept, on the last hours of the session.
        start = max(start, end - MAX_SESSION)
        last_hour = _floor_hour(max(start, end - timedelta(microseconds=1)))
        if imported_until is not None:
            if end <= imported_until:
                continue  # imported on an earlier update
        elif after is not None and last_hour <= after:
            continue  # imported before Home Assistant started
        first_free = after + _HOUR if after is not None else None
        duration = (end - start).total_seconds()
        hour = _floor_hour(start)
        while hour <= last_hour:
            if duration > 0:
                overlap = min(end, hour + _HOUR) - max(start, hour)
                share = float(energy) * overlap.total_seconds() / duration
            else:
                share = float(energy)
            target = max(hour, first_free) if first_free is not None else hour
            hours[target] += share
            hour += _HOUR
    return dict(hours)


def hourly_rows(
    hours: dict[datetime, float], cursor: Cursor, *, multiplier: float = 1.0
) -> tuple[list[dict[str, Any]], Cursor]:
    """Turn per-hour amounts into cumulative statistic rows after *cursor*."""
    rows: list[dict[str, Any]] = []
    running = cursor.sum
    for hour in sorted(hours):
        if cursor.start is not None and hour <= cursor.start:
            continue
        running += hours[hour] * multiplier
        rows.append({"start": hour, "sum": round(running, 4)})
    last_start = rows[-1]["start"] if rows else cursor.start
    return rows, Cursor(last_start, running)


def _local_day(moment: datetime) -> datetime:
    return dt_util.as_utc(dt_util.start_of_local_day(dt_util.as_local(moment)))


def _day_after(start: datetime) -> datetime:
    day = dt_util.as_local(start).date() + timedelta(days=1)
    return dt_util.as_utc(dt_util.start_of_local_day(day))


def _unused_readings(
    ordered: list[tuple[datetime, float]], cursor: Cursor
) -> tuple[datetime | None, list[tuple[datetime, float]]]:
    """Return the day of the cursor's reading and the readings after it.

    The reading is known by its time, or after a restart by its value among
    the readings from the cursor's day on. When it is no longer among them
    its day is unknown (None) and every reading of a later day is new.
    """
    if cursor.read_at is not None:
        later = [point for point in ordered if point[0] > cursor.read_at]
        return _local_day(cursor.read_at), later
    for index in range(len(ordered) - 1, -1, -1):
        read_at, value = ordered[index]
        if _local_day(read_at) < cursor.start:
            break
        if math.isclose(value, cursor.value, abs_tol=1e-6):
            return _local_day(read_at), ordered[index + 1 :]
    return None, [point for point in ordered if _local_day(point[0]) > cursor.start]


def rewritten_rows(
    amounts: dict[datetime, float], tail: list[tuple[datetime, float]]
) -> tuple[list[dict[str, Any]], list[tuple[datetime, float]]]:
    """Return the rows of a series to write again, and its new tail.

    *tail* is the ``(start, sum)`` of the latest rows of the series, oldest
    first. Its first row stays as it is; the rows after it are computed
    again from *amounts* (a stored row without an amount keeps what it
    added). Returned are the rows from the first one that differs from what
    is stored, or is new, to the end: every later ``sum`` depends on it.
    """
    stored = dict(tail)
    added = {
        start: total - before
        for (_start, before), (start, total) in itertools.pairwise(tail)
    }
    anchor, running = tail[0]
    rows: list[dict[str, Any]] = []
    first_changed: int | None = None
    for start in sorted({day for day in (*amounts, *stored) if day > anchor}):
        running += amounts[start] if start in amounts else added[start]
        total = round(running, 4)
        # "not <=", so that a stored sum that is not a number is written again.
        if first_changed is None and not (
            start in stored and abs(stored[start] - total) <= _SAME_SUM
        ):
            first_changed = len(rows)
        rows.append({"start": start, "sum": total})
    if first_changed is None:
        return [], tail
    changed = rows[first_changed:]
    # The rows before the first change keep the sums that are stored.
    kept = [row for row in tail if row[0] < changed[0]["start"]]
    return changed, [*kept, *((row["start"], row["sum"]) for row in changed)]


def period_rows(
    points: Iterable[tuple[datetime, float]],
    cursor: Cursor,
    *,
    multiplier: float = 1.0,
    max_daily: float | None = None,
) -> tuple[list[dict[str, Any]], Cursor]:
    """Turn cumulative readings into statistic rows that continue *cursor*.

    *points* are ``(read_at, register_value)`` pairs. Each consecutive pair
    yields one row booked at the local start of day of the earlier reading,
    with ``sum`` continuing from the cursor. A register that goes backwards
    (meter replaced or reset) contributes zero, and so does one that gains
    more than *max_daily* for each day between two readings (a wrong
    reading). *multiplier* converts the consumption, e.g. into a cost.

    The first pair starts at the reading the cursor stopped at, also when
    that reading is not among *points* any more: what the register gained
    since is booked on the day of the cursor's reading, or on the day after
    the cursor's row when that day is not known (after a restart). A pair
    that starts on the day of the cursor's row adds to that row, the last
    one of the series. A cursor
    without a register value (a series written before the value was kept)
    only takes the pairs that start after its day.
    """
    # Two readings of one moment (gas has dates only): the lower one first.
    ordered = sorted(points)
    if not ordered:
        return [], cursor
    if cursor.start is None:
        (prev_at, prev_value), new = ordered[0], ordered[1:]
        prev_day: datetime | None = _local_day(prev_at)
    elif cursor.value is None:
        new = [point for point in ordered if _local_day(point[0]) > cursor.start]
        if not new:
            return [], cursor
        (prev_at, prev_value), new = new[0], new[1:]
        prev_day = _local_day(prev_at)
    else:
        prev_value = cursor.value
        prev_day, new = _unused_readings(ordered, cursor)
        if prev_day is None:
            prev_day = _day_after(cursor.start)

    rows: list[dict[str, Any]] = []
    running = cursor.sum
    read_at = cursor.read_at
    for read_at, value in new:
        start = prev_day
        if cursor.start is not None:
            start = max(start, cursor.start)
        day = _local_day(read_at)
        gained = max(0.0, value - prev_value)
        if max_daily is not None and gained > max_daily * max(1, (day - start).days):
            _LOGGER.warning(
                "A meter reading is %s above the one before: not counted", gained
            )
            gained = 0.0
        running += gained * multiplier
        # The state is the meter register for consumption, the total for cost.
        state = value if multiplier == 1.0 else round(running, 4)
        row = {"start": start, "sum": round(running, 4), "state": state}
        if rows and rows[-1]["start"] == start:
            rows[-1] = row  # several readings on one day: one daily row
        else:
            rows.append(row)
        prev_value, prev_day = value, day
    if not rows:
        return [], cursor
    return rows, Cursor(rows[-1]["start"], running, prev_value, read_at)


def monthly_rows(months: Iterable[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Return one statistic row per billed month, booked at its local first day.

    The whole series is rebuilt from zero: Octopus can re-bill a past month,
    which changes every later ``sum``.
    """
    rows: list[dict[str, Any]] = []
    running = 0.0
    for month in months:
        day = dt_util.parse_date(month.get("month") or "")
        value = month.get(key)
        if day is None or value is None:
            continue
        running += float(value)
        rows.append(
            {
                "start": dt_util.as_utc(dt_util.start_of_local_day(day)),
                "state": round(float(value), 4),
                "sum": round(running, 4),
            }
        )
    return rows


def _day_start(day: dict[str, Any]) -> datetime | None:
    """Return the start of a day of consumption, None if it cannot be stored.

    A statistic starts on the hour; a day far in the past or in the future
    is a wrong answer, and the latest row decides where the series goes on.
    """
    start = parse_utc(day.get("start"))
    if (
        start is None
        or start.minute
        or start.second
        or start.microsecond
        or start < _EARLIEST
        or start > dt_util.utcnow() + MAX_READING_AHEAD
    ):
        return None
    return start


def _amount(value: Any) -> float | None:
    """Return a kWh or price as a finite float, else None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def daily_band_amounts(
    days: Iterable[dict[str, Any]], band: str
) -> dict[datetime, float]:
    """Return the kWh of one time band per day, keyed by the day's start."""
    amounts: dict[datetime, float] = {}
    for day in days:
        start = _day_start(day)
        value = _amount((day.get("bands") or {}).get(band))
        if start is not None and value is not None:
            amounts[start] = max(0.0, value)
    return amounts


def band_prices(
    products: Iterable[dict[str, Any]], moment: datetime
) -> dict[str, float] | None:
    """Return the €/kWh price of each band under the product valid at *moment*.

    None when no product covers that moment, when the product is indexed
    (its price is the spread over the wholesale price, not the price) or
    when it has no price. A single-rate product has the same price in every
    band.
    """
    current = product_valid_at(products, moment)
    if current is None or _is_indexed(current):
        return None
    pricing = current.get("pricing") or {}
    base = pricing.get("base")
    if base is None:
        return None
    return {
        "F1": float(base),
        "F2": float(pricing["f2"] if pricing.get("f2") is not None else base),
        "F3": float(pricing["f3"] if pricing.get("f3") is not None else base),
    }


def daily_costs(
    days: Iterable[dict[str, Any]], products: list[dict[str, Any]]
) -> dict[datetime, float]:
    """Return the energy cost of each day: kWh of every band x its price.

    Days without a usable price (indexed product, no product) are left out.
    """
    costs: dict[datetime, float] = {}
    for day in days:
        start = _day_start(day)
        bands = day.get("bands") or {}
        if start is None or not bands:
            continue
        prices = band_prices(products, start)
        if prices is None:
            continue
        cost = sum(
            max(0.0, kwh) * prices[band]
            for band, value in bands.items()
            if band in prices and (kwh := _amount(value)) is not None
        )
        if math.isfinite(cost):
            costs[start] = cost
    return costs


def readings_to_points(
    readings: Iterable[dict[str, Any]], *, date_key: str
) -> list[tuple[datetime, float]]:
    """Return ``(read_at, value)`` pairs from processed reading dicts.

    A reading that is not a finite number, or is dated in the future, is
    left out: it would be the base of the next difference.
    """
    latest = dt_util.utcnow() + MAX_READING_AHEAD
    points = []
    for reading in readings:
        raw_date, value = reading.get(date_key), reading.get("value")
        if not isinstance(raw_date, str) or value is None:
            continue
        if "T" in raw_date:
            read_at = dt_util.parse_datetime(raw_date)
        else:  # date only (gas readings): local midnight of that day
            parsed_date = dt_util.parse_date(raw_date)
            read_at = dt_util.start_of_local_day(parsed_date) if parsed_date else None
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if read_at is None or not math.isfinite(number):
            continue
        read_at = dt_util.as_utc(read_at)
        if read_at <= latest:
            points.append((read_at, number))
    return points


class StatisticsImporter:
    """Import the statistics of one config entry, remembering each cursor."""

    def __init__(self, hass: HomeAssistant, memory: EntryMemory | None = None) -> None:
        """Start with no cached cursors; they are read from the recorder once.

        *memory* keeps the register of each series of readings across
        restarts; without it a change of register is only seen while running.
        """
        self._hass = hass
        self._memory = memory
        self._cursors: dict[str, Cursor] = {}
        # statistic ID -> end of the last charging session imported
        self._session_ends: dict[str, datetime] = {}
        # statistic ID -> (start, sum) of the latest rows of a daily series
        self._tails: dict[str, list[tuple[datetime, float]]] = {}
        # statistic ID -> register its readings came from at the last import
        self._registers: dict[str, str | None] = {}
        # Cost series written from the daily consumption in this run
        self._daily_cost_ids: set[str] = set()
        # statistic ID -> rows last written by async_import_bills
        self._billed: dict[str, list[dict[str, Any]]] = {}

    async def _cursor(self, stat_id: str, *, register: bool = False) -> Cursor:
        """Return the cursor of a series, read from the recorder the first time.

        *register* says that the state of its rows is the meter register.
        """
        if (cursor := self._cursors.get(stat_id)) is not None:
            return cursor
        last = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, stat_id, True, {"sum", "state"}
        )
        rows = (last or {}).get(stat_id) or []
        cursor = Cursor()
        if rows:
            row = rows[0]
            cursor = Cursor(
                dt_util.utc_from_timestamp(row["start"]),
                row["sum"] or 0.0,
                row.get("state") if register else None,
            )
        if len(self._cursors) >= MAX_SERIES:
            # Both are read again when needed: device ids that keep changing
            # must not leave a cursor each for as long as Home Assistant runs.
            # The registers stay: they are not stored anywhere else, and
            # there is one for each series of readings.
            self._cursors.clear()
            self._session_ends.clear()
            self._tails.clear()
            self._daily_cost_ids.clear()
        self._cursors[stat_id] = cursor
        return cursor

    async def async_import(
        self,
        account_number: str,
        kind: str,
        points: list[tuple[datetime, float]],
        *,
        unit: str,
        unit_class: str | None,
        multiplier: float = 1.0,
        register: Cursor | None = None,
        register_id: str | None = None,
        max_daily: float | None = None,
    ) -> int:
        """Import new rows of one series; return how many were written.

        The state of a cost series (*multiplier*) is not the register: after
        a restart it takes the reading of *register*, the cursor that the
        consumption series of the same readings had, if both stopped on the
        same day. Otherwise it continues from the day after its last row.

        *register_id* names the meter register of *points*. When it changes
        between two imports the last reading used belongs to another
        register: nothing is booked between the two, and the series
        continues from the day after its last row.
        """
        stat_id = statistic_id(account_number, kind)
        cursor = await self._cursor(stat_id, register=multiplier == 1.0)
        if (
            cursor.value is None
            and register is not None
            and register.value is not None
            and cursor.start is not None
            and cursor.start == register.start
        ):
            cursor = Cursor(cursor.start, cursor.sum, register.value, register.read_at)
        if stat_id not in self._registers:
            if stat_id in self._stored_registers():
                # After a restart: the register of the last row written.
                self._registers[stat_id] = self._stored_registers()[stat_id]
            elif self._memory is not None:
                # A series older than the memory: its last row is taken as
                # a reading of this register, and remembered as such now,
                # so that a change before the next row is not missed.
                self._memory.remember(_REGISTERS, stat_id, register_id)
        if self._registers.setdefault(stat_id, register_id) != register_id:
            self._registers[stat_id] = register_id
            # Kept also when this import writes no row.
            cursor = Cursor(cursor.start, cursor.sum)
            self._cursors[stat_id] = cursor
        rows, cursor = period_rows(
            points, cursor, multiplier=multiplier, max_daily=max_daily
        )
        written = self._write(
            stat_id,
            _NAMES[kind].format(account=account_number),
            rows,
            cursor,
            unit=unit,
            unit_class=unit_class,
        )
        if written and self._memory is not None:
            # With the rows: the state of the last one is a reading of this
            # register, and that is what the next start continues from.
            self._memory.remember(_REGISTERS, stat_id, register_id)
        return written

    def _stored_registers(self) -> Mapping[str, Any]:
        """Return the register of each series, as remembered on disk."""
        return self._memory.section(_REGISTERS) if self._memory is not None else {}

    def _write(
        self,
        stat_id: str,
        name: str,
        rows: list[dict[str, Any]],
        cursor: Cursor,
        *,
        unit: str,
        unit_class: str | None,
    ) -> int:
        if not rows:
            return 0
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=stat_id,
            unit_class=unit_class,
            unit_of_measurement=unit,
        )
        async_add_external_statistics(
            self._hass, metadata, [StatisticData(**row) for row in rows]
        )
        self._cursors[stat_id] = cursor
        # The statistic id and its name both hold the account number.
        _LOGGER.debug("Imported %d rows into a statistic in %s", len(rows), unit)
        return len(rows)

    async def async_import_charging(
        self,
        account_number: str,
        device: dict[str, Any],
        *,
        price: float | None,
        discount: float,
    ) -> None:
        """Import smart and boost kWh of a device and the estimated saving.

        The saving is smart kWh x energy price x *discount* (a fraction): an
        estimate, since Octopus bills the lower of the device and meter kWh.
        It needs a single-rate *price*; no saving is imported without one.
        """
        sessions = device.get("chargingSessions") or []
        if not sessions:
            return
        series = device_series(account_number, device["id"])
        label = device.get("name") or account_number
        for kind, session_type in _SESSION_TYPES.items():
            stat_id = statistic_id(series, kind)
            cursor = await self._cursor(stat_id)
            rows, cursor = hourly_rows(
                session_hours(
                    sessions,
                    session_type,
                    cursor.start,
                    imported_until=self._session_ends.get(stat_id),
                ),
                cursor,
            )
            self._mark_sessions_imported(stat_id, sessions, session_type)
            self._write(
                stat_id,
                _NAMES[kind].format(account=label),
                rows,
                cursor,
                unit="kWh",
                unit_class="energy",
            )

        if price is None or discount <= 0:
            return
        stat_id = statistic_id(series, SMART_CHARGING_SAVING)
        cursor = await self._cursor(stat_id)
        rows, cursor = hourly_rows(
            session_hours(
                sessions,
                "SMART",
                cursor.start,
                imported_until=self._session_ends.get(stat_id),
            ),
            cursor,
            multiplier=price * discount,
        )
        self._mark_sessions_imported(stat_id, sessions, "SMART")
        self._write(
            stat_id,
            _NAMES[SMART_CHARGING_SAVING].format(account=label),
            rows,
            cursor,
            unit=self._hass.config.currency,
            unit_class=None,
        )

    def _mark_sessions_imported(
        self, stat_id: str, sessions: list[dict[str, Any]], session_type: str
    ) -> None:
        """Remember the end of the last finished session of *session_type*."""
        now = dt_util.utcnow()
        ends = [
            dt_util.as_utc(end)
            for session in sessions
            if session.get("type") == session_type
            and session.get("energy_kwh") is not None
            and (end := dt_util.parse_datetime(session.get("end") or "")) is not None
            and dt_util.as_utc(end) <= now
        ]
        if ends:
            self._session_ends[stat_id] = max(
                [*ends, *filter(None, [self._session_ends.get(stat_id)])]
            )

    async def async_import_account(
        self,
        account_number: str,
        account: dict[str, Any],
        *,
        smart_charging_discount: float = 0.0,
    ) -> None:
        """Import the electricity, gas and charging statistics of an account.

        *smart_charging_discount* is the Intelligent Octopus discount as a
        fraction (0.3 for 30 %).
        """
        electricity = readings_to_points(
            account.get("electricity_readings") or [], date_key="readAt"
        )
        register = None
        readings = account.get("electricity_readings") or []
        register_id = readings[-1].get("registerId") if readings else None
        if register_id is not None:
            register_id = str(register_id)[:64]
        if electricity:
            # Where the consumption series stood before this import. Not
            # when its register has changed: that reading is of the old one.
            consumption_id = statistic_id(account_number, ELECTRICITY)
            known = self._registers.get(
                consumption_id, self._stored_registers().get(consumption_id, _UNKNOWN)
            )
            if known is _UNKNOWN or known == register_id:
                register = await self._cursor(consumption_id, register=True)
            await self.async_import(
                account_number,
                ELECTRICITY,
                electricity,
                unit="kWh",
                unit_class="energy",
                register_id=register_id,
                max_daily=MAX_DAILY["kWh"],
            )
        daily = account.get("electricity_daily") or []
        if daily:
            await self.async_import_daily(
                account_number, daily, account.get("products") or []
            )
        elif electricity and not self._cost_is_daily(
            statistic_id(account_number, ELECTRICITY_COST)
        ):
            # Once the daily data wrote the cost, a history that cannot be
            # read after a restart is waited for: the days are added then.
            price = _flat_electricity_price(account)
            if price is not None:
                await self.async_import(
                    account_number,
                    ELECTRICITY_COST,
                    electricity,
                    unit=self._hass.config.currency,
                    unit_class=None,
                    multiplier=price,
                    register=register,
                    register_id=register_id,
                    max_daily=MAX_DAILY["kWh"],
                )

        gas = readings_to_points(
            account.get("gas_readings") or [], date_key="readingDate"
        )
        if gas:
            await self.async_import(
                account_number,
                GAS,
                gas,
                unit="m³",
                unit_class="volume",
                max_daily=MAX_DAILY["m³"],
            )

        self.async_import_bills(account_number, account.get("bills") or {})

        price = _flat_electricity_price(account)
        for device in account.get("devices") or []:
            if isinstance(device, dict) and device.get("id"):
                await self.async_import_charging(
                    account_number,
                    device,
                    price=price,
                    discount=smart_charging_discount,
                )

    def _cost_is_daily(self, stat_id: str) -> bool:
        """Return whether the daily consumption has written this cost series."""
        if stat_id in self._daily_cost_ids:
            return True
        return self._memory is not None and stat_id in self._memory.section(
            _DAILY_COSTS
        )

    async def _remember_daily_cost(self, stat_id: str) -> None:
        """Remember on disk that a cost series is daily, once it is stored.

        The recorder only queues the rows, and drops them if Home Assistant
        stops too early: remembered before, the old rows would stay for good.
        """
        if (
            self._memory is None
            or stat_id not in self._daily_cost_ids
            or stat_id in self._memory.section(_DAILY_COSTS)
        ):
            return
        written = [row for row in self._tails.get(stat_id, []) if row[0] != _BEFORE_ALL]
        if not written:
            return
        stored = dict(await self._stored_tail(stat_id, written[0][0]))
        if all(
            start in stored and abs(stored[start] - total) <= _SAME_SUM
            for start, total in written
        ):
            self._memory.remember(_DAILY_COSTS, stat_id, True)

    async def async_import_daily(
        self,
        account_number: str,
        days: list[dict[str, Any]],
        products: list[dict[str, Any]],
    ) -> None:
        """Import the daily kWh of each time band and the daily energy cost.

        The cost prices each band with the product valid on that day, so it
        works for single-rate and time-of-use tariffs alike.

        The cost series may hold rows made from the meter readings, each with
        the cost of every day until the next reading. The first time the
        daily data has a cost, the series is written whole, so that those
        days are not counted twice.
        """
        await self._remember_daily_cost(statistic_id(account_number, ELECTRICITY_COST))
        series = [
            (kind, daily_band_amounts(days, band), "kWh", "energy")
            for band, kind in ELECTRICITY_BANDS.items()
        ]
        series.append(
            (
                ELECTRICITY_COST,
                daily_costs(days, products),
                self._hass.config.currency,
                None,
            )
        )
        for kind, amounts, unit, unit_class in series:
            stat_id = statistic_id(account_number, kind)
            takeover = (
                kind == ELECTRICITY_COST
                and bool(amounts)
                and not self._cost_is_daily(stat_id)
            )
            rows, cursor, tail = await self._daily_rows(
                stat_id, amounts, whole=takeover
            )
            self._write(
                stat_id,
                _NAMES[kind].format(account=account_number),
                rows,
                cursor,
                unit=unit,
                unit_class=unit_class,
            )
            # Only now: a write that fails must not count as stored.
            self._tails[stat_id] = tail
            if takeover:
                self._daily_cost_ids.add(stat_id)

    async def _daily_rows(
        self, stat_id: str, amounts: dict[datetime, float], *, whole: bool = False
    ) -> tuple[list[dict[str, Any]], Cursor, list[tuple[datetime, float]]]:
        """Return the rows of a daily series to write, its cursor and its tail.

        New days are added, and the days of the last ``DAILY_REWRITE`` are
        written again when Octopus changed them or published one late. The
        rows before those are never touched, unless *whole* asks to compute
        every row again (a stored day without an amount keeps what it added).
        """
        cursor = await self._cursor(stat_id)
        tail = self._tails.get(stat_id)
        if whole and cursor.start is not None:
            tail = await self._stored_tail(stat_id, _EARLIEST)
            if tail:
                tail.insert(0, (_BEFORE_ALL, 0.0))
            else:  # deleted since the cursor was read
                cursor = Cursor()
        elif tail is None and cursor.start is not None:
            tail = await self._stored_tail(stat_id, cursor.start - DAILY_REWRITE)
        if not tail:
            new_series = cursor.start is None
            rows, cursor = hourly_rows(amounts, cursor)
            tail = [(row["start"], row["sum"]) for row in rows]
            if new_series and tail:
                # Nothing comes before the first row of a series written
                # whole, so that one can be corrected too.
                tail.insert(0, (_BEFORE_ALL, 0.0))
        else:
            rows, tail = rewritten_rows(amounts, tail)
            cursor = Cursor(*tail[-1])
        if tail:
            oldest = tail[-1][0] - DAILY_REWRITE
            recent = [row for row in tail if row[0] >= oldest]
            # The row before all goes when the first real row does.
            if not (tail[0][0] == _BEFORE_ALL and len(recent) == len(tail) - 1):
                tail = recent
        return rows, cursor, tail

    async def _stored_tail(
        self, stat_id: str, since: datetime
    ) -> list[tuple[datetime, float]]:
        """Return the ``(start, sum)`` of the rows of a series from *since* on."""
        stored = await get_instance(self._hass).async_add_executor_job(
            statistics_during_period,
            self._hass,
            since,
            None,
            {stat_id},
            "hour",
            None,
            {"sum"},
        )
        return sorted(
            (dt_util.utc_from_timestamp(row["start"]), row["sum"])
            for row in (stored or {}).get(stat_id) or []
            if row.get("sum") is not None
        )

    def async_import_bills(self, account_number: str, supplies: dict[str, Any]) -> None:
        """Import the billed consumption and cost of each month, per supply.

        A series is rewritten whole, and only when its rows changed (bills
        are read again every few hours and rarely change).
        """
        for commodity, supply in supplies.items():
            if commodity not in BILLED:
                continue
            months = supply.get("monthly") or []
            # The same months a year later, to plot next to the current ones.
            shifted = previous_year_months(months, dt_util.now().date())
            consumption_kind, cost_kind = BILLED[commodity]
            unit, unit_class = _BILLED_UNITS[commodity]
            for kind, key, kind_unit, kind_class, series in (
                (consumption_kind, "consumption", unit, unit_class, months),
                (cost_kind, "cost", self._hass.config.currency, None, months),
                (
                    f"{consumption_kind}{PREVIOUS_YEAR}",
                    "consumption",
                    unit,
                    unit_class,
                    shifted,
                ),
                (
                    f"{cost_kind}{PREVIOUS_YEAR}",
                    "cost",
                    self._hass.config.currency,
                    None,
                    shifted,
                ),
            ):
                stat_id = statistic_id(account_number, kind)
                rows = monthly_rows(series, key)
                if not rows or self._billed.get(stat_id) == rows:
                    continue
                self._write(
                    stat_id,
                    _NAMES[kind].format(account=account_number),
                    rows,
                    Cursor(rows[-1]["start"], rows[-1]["sum"]),
                    unit=kind_unit,
                    unit_class=kind_class,
                )
                self._billed[stat_id] = rows


def _flat_electricity_price(account: dict[str, Any]) -> float | None:
    """Return the €/kWh price of a single-rate tariff, else None.

    Register readings cannot be split by time band, so no cost is derived
    from them for time-of-use (F1/F2/F3) tariffs; nor for indexed tariffs,
    whose price is only the spread over the wholesale price.
    """
    product = account.get("current_electricity_product") or {}
    if product.get("isTimeOfUse") or _is_indexed(product):
        return None
    price = account.get("electricity_consumption_charge")
    try:
        return float(price) if price is not None else None
    except (TypeError, ValueError):
        return None
