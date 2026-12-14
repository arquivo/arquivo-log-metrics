"""Long-format CSV: ``log, period, scope, metric, value, days_measured, days_in_period``.

An empty value means *not measured* (or incomplete, see `reduce`), never zero.
"""

import csv
from collections.abc import Iterable
from typing import TextIO

from ..reduce import Row

HEADER = ("log", "period", "scope", "metric", "value", "days_measured", "days_in_period")


class CsvError(ValueError):
    pass


def write_rows(rows: Iterable[Row], out: TextIO) -> None:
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


def read_rows(stream: TextIO) -> list[Row]:
    reader = csv.reader(stream)
    header = next(reader, None)
    if header is None or tuple(header) != HEADER:
        raise CsvError(f"expected a CSV with the header {','.join(HEADER)}")
    rows = []
    for n, rec in enumerate(reader, 2):
        if not rec:
            continue
        if len(rec) != len(HEADER):
            raise CsvError(f"line {n}: expected {len(HEADER)} fields, got {len(rec)}")
        try:
            rows.append(
                Row(rec[0], rec[1], rec[2], rec[3], int(rec[4]) if rec[4] else None, int(rec[5]), int(rec[6]))
            )
        except ValueError:
            raise CsvError(f"line {n}: value, days_measured and days_in_period must be integers") from None
    return rows
