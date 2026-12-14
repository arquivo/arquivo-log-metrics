"""`reduce`: sum partials over periods, with coverage.

A local day *D* is complete for a scope and metric when every input it needs has a partial that measured
them. The inputs it needs are the UTC files that overlap the local day (with Lisbon in summer: files *D-1*
and *D*), plus the next file, because a request that ends after midnight is written to the next file with
its own (earlier) timestamp.

A period's value is the sum of its days. When some days are incomplete, the value is left empty unless
incomplete periods are allowed; then it is the sum of what was measured. A metric with no measured day is
always empty: *not measured* is never reported as zero.
"""

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo

from .config import SITE
from .discover import days as day_range
from .metrics import HOURLY_ORDER, SCOPE_ORDER, sort_metrics
from .partial import iter_partial_paths, read_partial

log = logging.getLogger(__name__)

BY = ("hour", "day", "month", "year")
MAX_WARNINGS = 10


class ReduceError(ValueError):
    pass


@dataclass(frozen=True)
class Row:
    log: str
    period: str
    scope: str
    metric: str
    value: int | None
    days_measured: int
    days_in_period: int


@cache
def required_inputs(day: date, tz: str) -> tuple[str, ...]:
    """UTC dates of the inputs a local day needs to be complete."""
    zone = ZoneInfo(tz)
    start = datetime.combine(day, time(), zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC) - timedelta(microseconds=1)
    return tuple(d.isoformat() for d in day_range(start.date(), end.date() + timedelta(days=1)))


def parse_bound(value: str | None, by: str, end: bool) -> date | None:
    """A ``--from``/``--to`` value (``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``) as the first or last day."""
    if value is None:
        return None
    try:
        parts = [int(p) for p in value.split("-")]
        if len(parts) == 1:
            return date(parts[0], 12, 31) if end else date(parts[0], 1, 1)
        if len(parts) == 2:
            first = date(parts[0], parts[1], 1)
            return period_end(first, "month") if end else first
        if len(parts) == 3:
            return date(*parts)
    except ValueError:
        pass
    raise ReduceError(f"invalid date {value!r}: use YYYY, YYYY-MM or YYYY-MM-DD")


def period_start(day: date, by: str) -> date:
    if by == "year":
        return day.replace(month=1, day=1)
    if by == "month":
        return day.replace(day=1)
    return day


def period_end(day: date, by: str) -> date:
    if by == "year":
        return day.replace(month=12, day=31)
    if by == "month":
        return (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return day


def period_of(day: date, by: str) -> str:
    if by == "year":
        return f"{day.year:04d}"
    if by == "month":
        return f"{day.year:04d}-{day.month:02d}"
    return day.isoformat()


class LogPartials:
    """The partials of one log."""

    def __init__(self, name: str):
        self.name = name
        self.partials: list[dict] = []
        self.by_date: dict[str, list[dict]] = defaultdict(list)
        self.timezone: str | None = None

    def add(self, p: dict) -> None:
        tz = p.get("timezone", "Europe/Lisbon")
        if self.timezone is None:
            self.timezone = tz
        elif tz != self.timezone:
            raise ReduceError(f"log {self.name}: partials use different time zones ({self.timezone}, {tz})")
        p["_scopes"] = frozenset(p["scopes"])
        p["_measured"] = frozenset(p["measured"])
        p["_measured_hourly"] = frozenset(p["measured_hourly"])
        self.partials.append(p)
        d = p["input"].get("date")
        if d:
            if self.by_date[d]:
                names = ", ".join(x["input"].get("name", "?") for x in [*self.by_date[d], p])
                log.warning("%s: several inputs for %s, all counted: %s", self.name, d, names)
            self.by_date[d].append(p)

    def scopes(self) -> list[str]:
        seen = {SITE: None}
        for p in self.partials:
            seen.update(dict.fromkeys(p["scopes"]))
        return list(seen)

    def metrics(self, hourly: bool) -> list[str]:
        key = "measured_hourly" if hourly else "measured"
        names = {m for p in self.partials for m in p[key]}
        return sort_metrics(names, HOURLY_ORDER if hourly else SCOPE_ORDER)

    def coverage(self, day: date, scope: str, metric: str, hourly: bool) -> tuple[bool, bool]:
        """``(complete, measured)``: whether every input the day needs measured the metric, and whether one
        of the inputs that overlap the day did (the next day's input, with only late lines, doesn't count)."""
        key = "_measured_hourly" if hourly else "_measured"
        complete, measured = True, False
        needed = required_inputs(day, self.timezone)
        for i, d in enumerate(needed):
            for p in self.by_date.get(d) or [None]:
                if p is not None and scope in p["_scopes"] and metric in p[key]:
                    measured = measured or i < len(needed) - 1
                else:
                    complete = False
        return complete, measured

    def data_days(self) -> list[date]:
        return sorted({date.fromisoformat(d) for p in self.partials for d in p["days"]})


def load_partials(
    partials_dirs: Iterable[str],
    logs: set[str] | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, LogPartials]:
    """Partials by log. With `start`/`end`, inputs dated more than two days outside them are skipped: a local
    day only needs the inputs of the UTC days around it (see `required_inputs`)."""
    lo = (start - timedelta(days=2)).isoformat() if start else None
    hi = (end + timedelta(days=2)).isoformat() if end else None
    out: dict[str, LogPartials] = {}
    for root in partials_dirs:
        for path in iter_partial_paths(root):
            p = read_partial(path)
            if logs and p.get("log") not in logs:
                continue
            d = p["input"].get("date")
            if d and ((lo and d < lo) or (hi and d > hi)):
                continue
            name = p.get("log", "?")
            out.setdefault(name, LogPartials(name)).add(p)
    return out


def reduce_log(
    lp: LogPartials,
    by: str,
    start: date | None = None,
    end: date | None = None,
    scopes: set[str] | None = None,
    metrics: set[str] | None = None,
    allow_incomplete: bool = False,
) -> list[Row]:
    if by not in BY:
        raise ReduceError(f"--by must be one of {', '.join(BY)}")
    hourly = by == "hour"
    data_days = lp.data_days()
    if not data_days:
        return []
    # Without bounds, only periods with data get a row; with bounds, every period does, so gaps show.
    only_with_data = start is None and end is None
    start = start or data_days[0]
    end = end or data_days[-1]
    if start > end:
        raise ReduceError(f"--from {start} is after --to {end}")
    # Periods are always whole: a month asked from its 15th is still the whole month, with its coverage.
    start, end = period_start(start, by), period_end(end, by)
    scope_list = [s for s in lp.scopes() if not scopes or s in scopes]
    metric_list = [m for m in lp.metrics(hourly) if not metrics or m in metrics]
    wanted_scopes = frozenset(scope_list)
    wanted_metrics = frozenset(metric_list)
    measured_key = "_measured_hourly" if hourly else "_measured"
    lo, hi = start.isoformat(), end.isoformat()

    # values[(day or day-hour, scope, metric)]
    values: dict[tuple[str, str, str], int] = defaultdict(int)
    for p in lp.partials:
        ok = p[measured_key] & wanted_metrics
        for day, entry in p["days"].items():
            if not lo <= day <= hi:
                continue
            if hourly:
                for hour, by_scope in entry.get("hours", {}).items():
                    for scope, counters in by_scope.items():
                        if scope in wanted_scopes:
                            for metric, n in counters.items():
                                if metric in ok:
                                    values[(f"{day}T{hour}", scope, metric)] += n
            else:
                for scope, counters in entry.get("scopes", {}).items():
                    if scope in wanted_scopes:
                        for metric, n in counters.items():
                            if metric in ok:
                                values[(day, scope, metric)] += n

    periods: dict[str, list[date]] = defaultdict(list)
    for d in day_range(start, end):
        if hourly:
            for h in range(24):
                periods[f"{d.isoformat()}T{h:02d}"].append(d)
        else:
            periods[period_of(d, by)].append(d)
    if only_with_data:
        with_data = set(data_days)
        periods = {k: ds for k, ds in periods.items() if any(d in with_data for d in ds)}

    rows = []
    for period, period_days in periods.items():
        keys = [period] if hourly else [d.isoformat() for d in period_days]
        for scope in scope_list:
            for metric in metric_list:
                cov = [lp.coverage(d, scope, metric, hourly) for d in period_days]
                n_complete = sum(1 for complete, _ in cov if complete)
                measured = any(m for _, m in cov)
                total = sum(values.get((k, scope, metric), 0) for k in keys)
                value = total if n_complete == len(period_days) or (allow_incomplete and measured) else None
                rows.append(Row(lp.name, period, scope, metric, value, n_complete, len(period_days)))
    return rows


def warn_incomplete(rows: list[Row]) -> int:
    """Log one line per incomplete log and period (per day for hourly periods); return how many."""
    worst: dict[tuple[str, str], Row] = {}
    for r in rows:
        if r.days_measured < r.days_in_period:
            k = (r.log, r.period[:10])
            if k not in worst or r.days_measured < worst[k].days_measured:
                worst[k] = r
    items = sorted(worst.items())
    if len(items) > MAX_WARNINGS:
        log.warning("%d incomplete periods; the first %d:", len(items), MAX_WARNINGS)
    for (name, period), r in items[:MAX_WARNINGS]:
        log.warning(
            "%s %s: incomplete, %d of %d days complete (e.g. %s %s); "
            "a day needs the inputs of the UTC days it overlaps and of the next day",
            name,
            period,
            r.days_measured,
            r.days_in_period,
            r.scope,
            r.metric,
        )
    return len(worst)
