import io

import pytest

from arquivo_log_metrics.outputs import gsheets
from arquivo_log_metrics.outputs.csv import CsvError, read_rows, write_rows
from arquivo_log_metrics.reduce import Row


class FakeSheet:
    def __init__(self, tabs=None):
        self.data: dict[str, list[list]] = tabs or {}

    def tabs(self):
        return list(self.data)

    def add_tab(self, title, rows, cols):
        self.data[title] = []

    def values(self, title):
        return [list(r) for r in self.data[title]]

    def write(self, title, cells):
        grid = self.data[title]
        for r, c, v in cells:
            while len(grid) < r:
                grid.append([])
            while len(grid[r - 1]) < c:
                grid[r - 1].append("")
            grid[r - 1][c - 1] = v


ROWS = [
    Row("arquivo.pt", "2026-11-30", "site", "requests", 100, 1, 1),
    Row("arquivo.pt", "2026-11-30", "site", "bytes_sent", 5000, 1, 1),
    Row("arquivo.pt", "2026-12-01", "site", "requests", None, 0, 1),
    Row("arquivo.pt", "2026-12-01", "site", "bytes_sent", None, 0, 1),
    Row("arquivo.pt", "2026-11-30", "cdx", "requests", 7, 1, 1),
    Row("arquivo.pt", "2026-11-30", "cdx", "future_metric", 1, 1, 1),
]


def test_csv_wide_and_long_round_trip():
    out = io.StringIO()
    write_rows(ROWS, out)
    assert out.getvalue().splitlines() == [
        "log,period,scope,days_complete,days_in_period,requests,bytes_sent,future_metric",
        "arquivo.pt,2026-11-30,site,1,1,100,5000,",
        "arquivo.pt,2026-12-01,site,0,1,,,",
        "arquivo.pt,2026-11-30,cdx,1,1,7,,1",
    ]
    back = read_rows(io.StringIO(out.getvalue()))
    # The wide shape has no cell for a metric a scope doesn't have; it reads back as not measured.
    assert [r for r in back if r.value is not None or r.metric in ("requests", "bytes_sent")][:4] == ROWS[:4]
    out = io.StringIO()
    write_rows(ROWS, out, "long")
    assert out.getvalue().splitlines()[:2] == [
        "log,period,scope,metric,value,days_measured,days_in_period",
        "arquivo.pt,2026-11-30,site,requests,100,1,1",
    ]
    assert read_rows(io.StringIO(out.getvalue())) == ROWS


@pytest.mark.parametrize(
    "text",
    [
        "",
        "a,b\n",
        "log,period,scope,metric,value,days_measured,days_in_period\nx,y\n",
        "log,period,scope,metric,value,days_measured,days_in_period\na,b,c,d,x,1,1\n",
        "log,period,scope,days_complete,days_in_period,requests\na,b,c,1,1,many\n",
    ],
)
def test_csv_errors(text):
    with pytest.raises(CsvError):
        read_rows(io.StringIO(text))


def test_publish_creates_tabs_and_rows():
    sheet = FakeSheet()
    new_tabs, changes = gsheets.plan(sheet, ROWS, {"cdx": "CDX Server API"})
    assert new_tabs == ["arquivo.pt", "CDX Server API"]
    gsheets.apply(sheet, new_tabs, changes)
    assert sheet.data["arquivo.pt"] == [
        ["Date", "Requests", "Bytes sent", "Coverage"],
        ["2026-11-30", 100, 5000],
        ["2026-12-01", "", "", "incomplete: 0/1 days"],
    ]
    assert sheet.data["CDX Server API"][0] == ["Date", "Requests", "future_metric", "Coverage"]
    # Running again changes nothing.
    assert gsheets.plan(sheet, ROWS, {"cdx": "CDX Server API"}) == ([], [])


def test_publish_upserts_rows_and_keeps_other_columns():
    sheet = FakeSheet(
        {
            "arquivo.pt": [
                ["Date", "Requests", "Notes", "Ratio"],
                ["2026-11-29", 1, "kept", "=B2/2"],
                ["2026-11-30", 99, "", "=B3/2"],
            ]
        }
    )
    new_tabs, changes = gsheets.plan(sheet, ROWS[:4], {})
    assert new_tabs == []
    assert [(c.a1, c.old, c.new) for c in changes] == [
        ("E1", "", "Bytes sent"),
        ("F1", "", "Coverage"),
        ("B3", 99, 100),
        ("E3", "", 5000),
        ("A4", "", "2026-12-01"),
        ("F4", "", "incomplete: 0/1 days"),
    ]
    gsheets.apply(sheet, new_tabs, changes)
    assert sheet.data["arquivo.pt"][1] == ["2026-11-29", 1, "kept", "=B2/2"]
    assert sheet.data["arquivo.pt"][2][:4] == ["2026-11-30", 100, "", "=B3/2"]


def test_publish_monthly_rows_use_a_month_column():
    rows = [Row("a", "2026-12", "site", "requests", 5, 31, 31)]
    assert gsheets.desired_tabs(rows, {})["a"][0] == ["Month", "Requests", "Coverage"]


def test_publish_refuses_mixed_periods_and_too_many_cells(monkeypatch):
    rows = [
        Row("a", "2026-12", "site", "requests", 1, 1, 1),
        Row("a", "2026-12-01", "site", "requests", 1, 1, 1),
    ]
    with pytest.raises(gsheets.PublishError, match="mix"):
        gsheets.plan(FakeSheet(), rows, {})
    monkeypatch.setattr(gsheets, "MAX_CELLS", 5)
    with pytest.raises(gsheets.PublishError, match="Google Sheets limit"):
        gsheets.plan(FakeSheet(), ROWS, {})


def test_publish_refuses_tab_collisions():
    rows = [Row("a", "2026-12", "site", "requests", 1, 1, 1), Row("b", "2026-12", "x", "requests", 1, 1, 1)]
    with pytest.raises(gsheets.PublishError, match="would hold both"):
        gsheets.plan(FakeSheet(), rows, {"x": "a"})


def test_write_runs_group_adjacent_cells():
    cells = [(2, 1, "d"), (2, 2, 5), (2, 3, 6), (3, 1, "e"), (2, 5, 9)]
    assert gsheets.runs(cells) == [(2, 1, ["d", 5, 6]), (2, 5, [9]), (3, 1, ["e"])]


def test_column_letters():
    assert [gsheets.column_letter(n) for n in (1, 26, 27, 52, 703)] == ["A", "Z", "AA", "AZ", "AAA"]
