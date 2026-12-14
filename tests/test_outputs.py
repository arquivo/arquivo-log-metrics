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
    Row("arquivo.pt", "2026-11", "site", "requests", 100, 30, 30),
    Row("arquivo.pt", "2026-11", "site", "bytes_sent", 5000, 30, 30),
    Row("arquivo.pt", "2026-12", "site", "requests", None, 13, 31),
    Row("arquivo.pt", "2026-12", "site", "bytes_sent", None, 13, 31),
    Row("arquivo.pt", "2026-11", "cdx", "requests", 7, 30, 30),
    Row("arquivo.pt", "2026-11", "cdx", "future_metric", 1, 30, 30),
]


def test_csv_round_trip():
    out = io.StringIO()
    write_rows(ROWS, out)
    assert out.getvalue().splitlines()[:2] == [
        "log,period,scope,metric,value,days_measured,days_in_period",
        "arquivo.pt,2026-11,site,requests,100,30,30",
    ]
    assert "arquivo.pt,2026-12,site,requests,,13,31" in out.getvalue()
    assert read_rows(io.StringIO(out.getvalue())) == ROWS


@pytest.mark.parametrize(
    "text",
    [
        "",
        "a,b\n",
        "log,period,scope,metric,value,days_measured,days_in_period\nx,y\n",
        "log,period,scope,metric,value,days_measured,days_in_period\na,b,c,d,x,1,1\n",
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
        ["Year", "Month", "Requests", "Bytes sent", "Coverage"],
        [2026, 11, 100, 5000],
        [2026, 12, "", "", "incomplete: 13/31 days"],
    ]
    assert sheet.data["CDX Server API"][0] == ["Year", "Month", "Requests", "future_metric", "Coverage"]
    # Running again changes nothing.
    assert gsheets.plan(sheet, ROWS, {"cdx": "CDX Server API"}) == ([], [])


def test_publish_upserts_rows_and_keeps_other_columns():
    sheet = FakeSheet(
        {
            "arquivo.pt": [
                ["Year", "Month", "Requests", "Notes", "Ratio"],
                ["2026", "10", 1, "kept", "=C2/2"],
                [2026.0, 11.0, 99, "", "=C3/2"],
            ]
        }
    )
    new_tabs, changes = gsheets.plan(sheet, ROWS[:4], {})
    assert new_tabs == []
    assert [(c.a1, c.old, c.new) for c in changes] == [
        ("F1", "", "Bytes sent"),
        ("G1", "", "Coverage"),
        ("C3", 99, 100),
        ("F3", "", 5000),
        ("A4", "", 2026),
        ("B4", "", 12),
        ("G4", "", "incomplete: 13/31 days"),
    ]
    gsheets.apply(sheet, new_tabs, changes)
    assert sheet.data["arquivo.pt"][1] == ["2026", "10", 1, "kept", "=C2/2"]
    assert sheet.data["arquivo.pt"][2][:5] == [2026.0, 11.0, 100, "", "=C3/2"]


def test_publish_takes_monthly_rows_only():
    with pytest.raises(gsheets.PublishError, match="monthly"):
        gsheets.plan(FakeSheet(), [Row("a", "2026-12-03", "site", "requests", 1, 1, 1)], {})


def test_publish_refuses_tab_collisions():
    rows = [Row("a", "2026-12", "site", "requests", 1, 1, 1), Row("b", "2026-12", "x", "requests", 1, 1, 1)]
    with pytest.raises(gsheets.PublishError, match="would hold both"):
        gsheets.plan(FakeSheet(), rows, {"x": "a"})


def test_column_letters():
    assert [gsheets.column_letter(n) for n in (1, 26, 27, 52, 703)] == ["A", "Z", "AA", "AZ", "AAA"]
