"""CSV output of `reduce`, in two shapes.

- **wide** (default): one row per log, period and scope, one column per metric::

      log,period,scope,days_complete,days_in_period,requests,requests_filtered,…

- **long**: one row per log, period, scope and metric::

      log,period,scope,metric,value,days_measured,days_in_period

An empty value means *not measured* (or incomplete, see `reduce`), never zero. In the wide shape,
``days_complete`` is that of ``requests``, which every input measures; a metric with fewer complete days is
empty unless incomplete periods are allowed.
"""

import csv
from collections.abc import Iterable
from typing import TextIO

from ..metrics import SCOPE_ORDER, sort_metrics
from ..reduce import Row

HEADER = ("log", "period", "scope", "metric", "value", "days_measured", "days_in_period")
WIDE_KEYS = ("log", "period", "scope", "days_complete", "days_in_period")
SHAPES = ("wide", "long")


class CsvError(ValueError):
    pass


def write_rows(rows: Iterable[Row], out: TextIO, shape: str = "wide") -> None:
    if shape == "long":
        write_long(rows, out)
    else:
        write_wide(rows, out)


def write_long(rows: Iterable[Row], out: TextIO) -> None:
    w = csv.writer(out, lineterminator="\n")
    w.writerow(HEADER)
    for r in rows:
        w.writerow(
            (
                r.log,
                r.period,
                r.scope,
                r.metric,
                "" if r.value is None else r.value,
                r.days_measured,
                r.days_in_period,
            )
        )


def to_wide(rows: Iterable[Row]) -> tuple[list[str], list[tuple[tuple[str, str, str], int, int, dict]]]:
    """Metric names, and ``((log, period, scope), days_complete, days_in_period, {metric: value})`` per row,
    in the order the rows come in."""
    groups: dict[tuple[str, str, str], dict[str, Row]] = {}
    for r in rows:
        groups.setdefault((r.log, r.period, r.scope), {})[r.metric] = r
    metrics = sort_metrics({m for g in groups.values() for m in g}, SCOPE_ORDER)
    out = []
    for key, by_metric in groups.items():
        ref = by_metric.get("requests") or max(by_metric.values(), key=lambda r: r.days_measured)
        values = {m: r.value for m, r in by_metric.items()}
        out.append((key, ref.days_measured, ref.days_in_period, values))
    return metrics, out


def write_wide(rows: Iterable[Row], out: TextIO) -> None:
    metrics, records = to_wide(rows)
    w = csv.writer(out, lineterminator="\n")
    w.writerow((*WIDE_KEYS, *metrics))
    for (log, period, scope), complete, days, values in records:
        cells = (values.get(m) for m in metrics)
        w.writerow((log, period, scope, complete, days, *("" if v is None else v for v in cells)))


def _int(text: str) -> int | None:
    return int(text) if text else None


def read_rows(stream: TextIO) -> list[Row]:
    """Rows from either shape, recognised by the header."""
    reader = csv.reader(stream)
    header = next(reader, None)
    if header is None:
        raise CsvError("empty CSV")
    if tuple(header) == HEADER:
        wide = False
    elif tuple(header[: len(WIDE_KEYS)]) == WIDE_KEYS:
        wide = True
        metrics = header[len(WIDE_KEYS) :]
    else:
        wide_header, long_header = ",".join(WIDE_KEYS) + ",<metrics>", ",".join(HEADER)
        raise CsvError(f"expected a CSV from reduce, with the header {wide_header} or {long_header}")
    rows = []
    for n, rec in enumerate(reader, 2):
        if not rec:
            continue
        if len(rec) != len(header):
            raise CsvError(f"line {n}: expected {len(header)} fields, got {len(rec)}")
        try:
            if wide:
                complete, days = int(rec[3]), int(rec[4])
                for metric, value in zip(metrics, rec[len(WIDE_KEYS) :], strict=True):
                    rows.append(Row(rec[0], rec[1], rec[2], metric, _int(value), complete, days))
            else:
                rows.append(Row(rec[0], rec[1], rec[2], rec[3], _int(rec[4]), int(rec[5]), int(rec[6])))
        except ValueError:
            raise CsvError(f"line {n}: values and day counts must be integers") from None
    return rows
