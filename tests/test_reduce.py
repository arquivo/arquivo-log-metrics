import json
from datetime import date, timedelta

import pytest

from arquivo_log_metrics.partial import (
    FORMAT,
    FORMAT_VERSION,
    PartialError,
    iter_partial_paths,
    partial_path,
    read_partial,
    write_partial,
)
from arquivo_log_metrics.reduce import (
    LogPartials,
    ReduceError,
    load_partials,
    parse_bound,
    reduce_log,
    required_inputs,
)

MEASURED = ["requests", "bytes_sent", "pages"]


def partial(
    file_date, days, measured=MEASURED, scopes=("site",), tz="UTC", log="arquivo.pt", hourly=("requests",)
):
    return {
        "format": FORMAT,
        "format_version": 1,
        "log": log,
        "timezone": tz,
        "input": {"name": f"logfile.{file_date}.tar.gz", "date": file_date, "size": 1, "mtime": "x"},
        "scopes": list(scopes),
        "measured": list(measured),
        "measured_hourly": list(hourly),
        "days": days,
    }


def day(requests, bytes_sent=0, scope="site", hours=None, **more):
    counters = {"requests": requests, "bytes_sent": bytes_sent, **more}
    return {"scopes": {scope: counters}, "hours": hours or {}}


def lp(*partials):
    out = LogPartials("arquivo.pt")
    for p in partials:
        out.add(json.loads(json.dumps(p)))
    return out


def rows_by(rows, **match):
    return [r for r in rows if all(getattr(r, k) == v for k, v in match.items())]


# -- partial files ---------------------------------------------------------------------------------------


def test_write_read_and_paths(tmp_path):
    path = partial_path(tmp_path, "2026-12-03", "logfile.2026-12-03.tar.gz")
    assert path == tmp_path / "2026" / "logfile.2026-12-03.tar.gz.json"
    write_partial(path, partial("2026-12-03", {}) | {"future_key": 1})
    assert read_partial(path)["future_key"] == 1
    assert list(iter_partial_paths(tmp_path)) == [path]
    assert list(path.parent.iterdir()) == [path]  # no temporary file left behind


def test_newer_format_is_refused(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps(partial("2026-12-03", {}) | {"format_version": FORMAT_VERSION + 1}))
    with pytest.raises(PartialError, match="upgrade"):
        read_partial(path)
    path.write_text("{}")
    with pytest.raises(PartialError, match="not an arquivo-log-metrics partial"):
        read_partial(path)
    path.write_text("{")
    with pytest.raises(PartialError, match="cannot read"):
        read_partial(path)


# -- coverage --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("d", "tz", "expected"),
    [
        ("2026-12-03", "UTC", ("2026-12-03", "2026-12-04")),
        ("2026-12-03", "Europe/Lisbon", ("2026-12-03", "2026-12-04")),  # winter: UTC+0
        (
            "2026-07-03",
            "Europe/Lisbon",
            ("2026-07-02", "2026-07-03", "2026-07-04"),
        ),  # summer: first hour in D-1
        ("2026-03-29", "Europe/Lisbon", ("2026-03-29", "2026-03-30")),  # spring forward: 23 hours
        ("2026-10-25", "Europe/Lisbon", ("2026-10-24", "2026-10-25", "2026-10-26")),  # fall back: 25 hours
    ],
)
def test_required_inputs(d, tz, expected):
    assert required_inputs(date.fromisoformat(d), tz) == expected


def three_days():
    return [partial(f"2026-12-0{i}", {f"2026-12-0{i}": day(10 * i, 100 * i)}) for i in (1, 2, 3, 4)]


def test_complete_and_incomplete_days():
    rows = reduce_log(lp(*three_days()), "day", date(2026, 12, 1), date(2026, 12, 4))
    req = {r.period: (r.value, r.days_measured) for r in rows_by(rows, metric="requests")}
    # 12-04 needs 12-05, which is missing.
    assert req == {
        "2026-12-01": (10, 1),
        "2026-12-02": (20, 1),
        "2026-12-03": (30, 1),
        "2026-12-04": (None, 0),
    }


def test_month_with_missing_days_is_empty_unless_allowed():
    ps = three_days()
    rows = reduce_log(lp(*ps), "month", date(2026, 12, 1), date(2026, 12, 31))
    (r,) = rows_by(rows, metric="requests")
    assert (r.period, r.value, r.days_measured, r.days_in_period) == ("2026-12", None, 3, 31)
    rows = reduce_log(lp(*ps), "month", date(2026, 12, 1), date(2026, 12, 31), allow_incomplete=True)
    (r,) = rows_by(rows, metric="requests")
    assert r.value == 100 and r.days_measured == 3


def test_full_month_sums_days():
    ps = [partial(f"2026-11-{i:02d}", {f"2026-11-{i:02d}": day(1, 2)}) for i in range(1, 31)]
    ps.append(partial("2026-12-01", {"2026-11-30": day(5)}))  # a late line of 30 Nov in the next file
    rows = reduce_log(lp(*ps), "month", date(2026, 11, 1), date(2026, 11, 30))
    got = {r.metric: (r.value, r.days_measured, r.days_in_period) for r in rows}
    assert got["requests"] == (35, 30, 30)
    assert got["bytes_sent"] == (60, 30, 30)


def test_metric_missing_from_an_older_partial_is_not_measured():
    old = partial("2026-12-01", {"2026-12-01": day(1)}, measured=["requests", "bytes_sent"])
    new = partial("2026-12-02", {"2026-12-02": day(2, pages=1)})
    rows = reduce_log(lp(old, new), "day", date(2026, 12, 1), date(2026, 12, 1))
    got = {r.metric: (r.value, r.days_measured) for r in rows}
    # Day 1 needs files 1 and 2; file 1 didn't measure pages, so pages on day 1 is not measured, not zero.
    assert got["pages"] == (None, 0)
    assert got["requests"] == (1, 1)


def test_scope_missing_from_an_older_partial_is_not_measured():
    old = partial("2026-12-01", {"2026-12-01": day(1)})
    new = partial("2026-12-02", {"2026-12-02": day(2, scope="cdx")}, scopes=("site", "cdx"))
    rows = reduce_log(lp(old, new), "day", date(2026, 12, 1), date(2026, 12, 1))
    assert {r.scope for r in rows} == {"site", "cdx"}
    assert all(r.value is None for r in rows_by(rows, scope="cdx"))


def test_zero_is_a_measured_value():
    ps = [partial("2026-12-01", {"2026-12-01": day(3)}), partial("2026-12-02", {})]
    rows = reduce_log(lp(*ps), "day", date(2026, 12, 1), date(2026, 12, 1))
    assert rows_by(rows, metric="pages")[0].value == 0


def test_hourly():
    hours = {"00": {"site": {"requests": 2}}, "13": {"site": {"requests": 3}}}
    ps = [partial("2026-12-01", {"2026-12-01": day(5, hours=hours)}), partial("2026-12-02", {})]
    rows = reduce_log(lp(*ps), "hour", date(2026, 12, 1), date(2026, 12, 1))
    got = {r.period: r.value for r in rows}
    assert (
        len(got) == 24
        and got["2026-12-01T00"] == 2
        and got["2026-12-01T13"] == 3
        and got["2026-12-01T05"] == 0
    )


def test_filters_and_errors():
    ps = three_days()
    rows = reduce_log(lp(*ps), "year", None, None, metrics={"bytes_sent"})
    assert {(r.period, r.metric) for r in rows} == {("2026", "bytes_sent")}
    with pytest.raises(ReduceError, match="after"):
        reduce_log(lp(*ps), "day", date(2026, 12, 5), date(2026, 12, 1))
    with pytest.raises(ReduceError, match="time zones"):
        lp(partial("2026-12-01", {}), partial("2026-12-02", {}, tz="Europe/Lisbon"))
    assert reduce_log(lp(), "month") == []


@pytest.mark.parametrize(
    ("value", "end", "expected"),
    [
        ("2026", False, date(2026, 1, 1)),
        ("2026", True, date(2026, 12, 31)),
        ("2024-02", True, date(2024, 2, 29)),
        ("2026-12", True, date(2026, 12, 31)),
        ("2026-12-03", True, date(2026, 12, 3)),
        (None, True, None),
    ],
)
def test_parse_bound(value, end, expected):
    assert parse_bound(value, "month", end) == expected


def test_parse_bound_errors():
    with pytest.raises(ReduceError):
        parse_bound("2026-13", "month", False)


def test_load_partials_by_log_and_window(tmp_path):
    for p in [*three_days(), partial("2026-12-02", {}, log="sobre.arquivo.pt"), partial("2026-11-01", {})]:
        write_partial(partial_path(tmp_path / p["log"], p["input"]["date"], p["input"]["name"]), p)
    logs = load_partials([str(tmp_path)], None, date(2026, 12, 2), date(2026, 12, 2))
    assert sorted(logs) == ["arquivo.pt", "sobre.arquivo.pt"]
    assert sorted(logs["arquivo.pt"].by_date) == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert list(load_partials([str(tmp_path)], {"sobre.arquivo.pt"})) == ["sobre.arquivo.pt"]


def test_periods_are_whole():
    ps = [partial(f"2026-12-{i:02d}", {f"2026-12-{i:02d}": day(1)}) for i in range(1, 32)]
    ps.append(partial("2027-01-01", {}))
    rows = reduce_log(lp(*ps), "month", date(2026, 12, 15), date(2026, 12, 20))
    (r,) = rows_by(rows, metric="requests")
    assert (r.period, r.value, r.days_measured, r.days_in_period) == ("2026-12", 31, 31, 31)
    rows = reduce_log(lp(*ps[15:]), "month")  # data from the 16th only: the month is incomplete
    (r,) = rows_by(rows, metric="requests")
    assert (r.value, r.days_measured, r.days_in_period) == (None, 16, 31)
    (r,) = rows_by(reduce_log(lp(*ps), "year", date(2026, 12, 1)), metric="requests")
    assert (r.period, r.days_in_period) == ("2026", 365)


def test_west_of_utc_needs_two_days_after(tmp_path):
    for i in range(1, 34):  # 31 Dec in New York needs the inputs of 31 Dec, 1 Jan and 2 Jan
        d = date(2026, 11, 30) + timedelta(days=i)
        p = partial(d.isoformat(), {d.isoformat(): day(1)}, tz="America/New_York")
        write_partial(partial_path(tmp_path, p["input"]["date"], p["input"]["name"]), p)
    (lp_,) = load_partials([str(tmp_path)], None, date(2026, 12, 1), date(2026, 12, 31)).values()
    (r,) = rows_by(reduce_log(lp_, "month", date(2026, 12, 1), date(2026, 12, 31)), metric="requests")
    assert (r.days_measured, r.days_in_period) == (31, 31)


def test_several_inputs_for_a_date_are_reported(caplog):
    lp(
        partial("2026-12-01", {}),
        partial("2026-12-01", {}) | {"input": {"name": "x.bak", "date": "2026-12-01"}},
    )
    assert "several inputs for 2026-12-01" in caplog.text


def test_allow_incomplete_gives_what_was_measured_even_without_a_complete_day():
    only = partial("2026-12-01", {"2026-12-01": day(7)}, measured=["requests"])
    (r,) = rows_by(reduce_log(lp(only), "day", allow_incomplete=True), metric="requests")
    assert (r.value, r.days_measured) == (7, 0)  # 2026-12-02 is missing, so the day is not complete
    (r,) = rows_by(reduce_log(lp(only), "day"), metric="requests")
    assert r.value is None
    # A metric no input measured stays empty, even when incomplete periods are allowed.
    other = partial("2026-12-02", {}, measured=["requests", "pages"])
    (r,) = rows_by(
        reduce_log(lp(only, other), "day", date(2026, 12, 1), date(2026, 12, 1), allow_incomplete=True),
        metric="pages",
    )
    assert r.value is None  # only the next day's input, with the day's late lines, measured pages


def test_without_bounds_only_periods_with_data_get_a_row():
    ps = [partial("2026-01-10", {"2026-01-10": day(1)}), partial("2026-12-02", {"2026-12-02": day(2)})]
    rows = rows_by(reduce_log(lp(*ps), "day", allow_incomplete=True), metric="requests")
    assert [r.period for r in rows] == ["2026-01-10", "2026-12-02"]
    rows = rows_by(reduce_log(lp(*ps), "month", allow_incomplete=True), metric="requests")
    assert [(r.period, r.days_in_period) for r in rows] == [("2026-01", 31), ("2026-12", 31)]
    # With bounds, every period is there, so gaps show.
    rows = rows_by(reduce_log(lp(*ps), "month", date(2026, 1, 1), date(2026, 12, 31)), metric="requests")
    assert len(rows) == 12
