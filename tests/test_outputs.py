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


# -- --layout single ---------------------------------------------------------------------------------------

TITLES = {"cdx": "CDX Server API", "replay": "Replay (framed)"}


def single(rows, sheet, titles=TITLES, tab="Metrics"):
    new_tabs, changes = gsheets.plan(sheet, rows, titles, "single", tab)
    gsheets.apply(sheet, new_tabs, changes)
    return new_tabs, changes


def test_single_layout_writes_one_row_per_date_log_and_scope():
    sheet = FakeSheet()
    rows = [*ROWS, Row("memorial.arquivo.pt", "2026-11-30", "site", "pages", 3, 1, 1)]
    assert single(rows, sheet)[0] == ["Metrics"]
    assert sheet.data == {
        "Metrics": [
            ["Date", "Log", "Scope", "Requests", "Bytes sent", "Pages", "future_metric", "Coverage"],
            ["2026-11-30", "arquivo.pt", "Site", 100, 5000],
            ["2026-11-30", "arquivo.pt", "CDX Server API", 7, "", "", 1],
            ["2026-11-30", "memorial.arquivo.pt", "Site", "", "", 3],
            ["2026-12-01", "arquivo.pt", "Site", "", "", "", "", "incomplete: 0/1 days"],
        ]
    }
    # Running again changes nothing; a changed value only rewrites its cell.
    assert gsheets.plan(sheet, rows, TITLES, "single", "Metrics") == ([], [])
    rows[4] = Row("arquivo.pt", "2026-11-30", "cdx", "requests", 8, 1, 1)
    _, changes = single(rows, sheet)
    assert [(c.a1, c.old, c.new) for c in changes] == [("D3", 7, 8)]


def test_single_layout_publishes_logs_in_separate_calls_into_one_tab():
    sheet = FakeSheet()
    single([Row("a", "2026-12-01", "site", "requests", 1, 1, 1)], sheet)
    single([Row("b", "2026-12-01", "site", "requests", 2, 1, 1)], sheet)
    single([Row("a", "2026-12-02", "site", "requests", 3, 1, 1)], sheet)
    assert sheet.data["Metrics"][1:] == [
        ["2026-12-01", "a", "Site", 1],
        ["2026-12-01", "b", "Site", 2],
        ["2026-12-02", "a", "Site", 3],
    ]
    # Republishing one log leaves the other's rows alone.
    _, changes = single([Row("b", "2026-12-01", "site", "requests", 5, 1, 1)], sheet)
    assert [(c.a1, c.new) for c in changes] == [("D3", 5)]


def test_single_layout_matches_rows_by_every_key_in_a_hand_sorted_tab():
    sheet = FakeSheet(
        {
            "Metrics": [
                ["Notes", "Scope", "Log", "Date", "Requests"],
                ["x", "Site", "b", "2026-12-01", 2],
                ["y", "CDX Server API", "a", "2026-12-01", 7],
                ["z", "Site", "a", "2026-12-02", 3],
                ["w", "Site", "a", "2026-12-01", 1],
            ]
        }
    )
    rows = [
        Row("a", "2026-12-01", "site", "requests", 10, 1, 1),
        Row("a", "2026-12-01", "cdx", "requests", 70, 1, 1),
        Row("a", "2026-12-01", "cdx", "pages", 4, 1, 1),
        Row("a", "2026-12-03", "site", "requests", 30, 1, 1),
    ]
    new_tabs, changes = gsheets.plan(sheet, rows, TITLES, "single", "Metrics")
    assert new_tabs == []
    assert [(c.a1, c.old, c.new) for c in changes] == [
        ("F1", "", "Pages"),
        ("G1", "", "Coverage"),
        ("E5", 1, 10),
        ("E3", 7, 70),
        ("F3", "", 4),
        ("D6", "", "2026-12-03"),
        ("C6", "", "a"),
        ("B6", "", "Site"),
        ("E6", "", 30),
    ]
    gsheets.apply(sheet, new_tabs, changes)
    tab = sheet.data["Metrics"]
    assert [r[:5] for r in tab[1:4]] == [
        ["x", "Site", "b", "2026-12-01", 2],
        ["y", "CDX Server API", "a", "2026-12-01", 70],
        ["z", "Site", "a", "2026-12-02", 3],
    ]
    assert tab[4][:5] == ["w", "Site", "a", "2026-12-01", 10]
    assert tab[5][1:5] == ["Site", "a", "2026-12-03", 30]


def test_single_layout_orders_new_rows_by_period_log_and_scope():
    rows = [
        Row("b", "2026-12-02", "site", "requests", 1, 1, 1),
        Row("a", "2026-12-02", "zzz", "requests", 1, 1, 1),
        Row("a", "2026-12-02", "replay", "requests", 1, 1, 1),
        Row("a", "2026-12-02", "cdx", "requests", 1, 1, 1),
        Row("a", "2026-12-02", "site", "requests", 1, 1, 1),
        Row("a", "2026-12-01", "site", "requests", 1, 1, 1),
    ]
    sheet = FakeSheet()
    single(rows, sheet)
    # Logs in the order they come, the site first, then the services in config order, then the others.
    assert [r[:3] for r in sheet.data["Metrics"][1:]] == [
        ["2026-12-01", "a", "Site"],
        ["2026-12-02", "b", "Site"],
        ["2026-12-02", "a", "Site"],
        ["2026-12-02", "a", "CDX Server API"],
        ["2026-12-02", "a", "Replay (framed)"],
        ["2026-12-02", "a", "zzz"],
    ]


def test_single_layout_by_month_and_refusals():
    month = [Row("a", "2026-12", "site", "requests", 5, 31, 31)]
    columns = gsheets.desired_tabs(month, {}, "single", "M")["M"][0]
    assert columns == ["Month", "Log", "Scope", "Requests", "Coverage"]
    with pytest.raises(gsheets.PublishError, match="mix"):
        gsheets.plan(FakeSheet(), [*month, Row("b", "2026-12-01", "site", "requests", 1, 1, 1)], {}, "single")
    with pytest.raises(gsheets.PublishError, match="unknown layout"):
        gsheets.plan(FakeSheet(), month, {}, "pivot")


def test_single_layout_refuses_two_scopes_with_one_label_in_a_log():
    same = {"x": "API", "y": "API"}
    rows = [Row("a", "2026-12", "x", "requests", 1, 1, 1), Row("a", "2026-12", "y", "requests", 1, 1, 1)]
    with pytest.raises(gsheets.PublishError, match="scope 'API' of 'a' would hold both"):
        gsheets.plan(FakeSheet(), rows, same, "single")
    # A service titled like the site-wide rows.
    rows = [Row("a", "2026-12", "site", "requests", 1, 1, 1), Row("a", "2026-12", "x", "requests", 1, 1, 1)]
    with pytest.raises(gsheets.PublishError, match="scope 'Site' of 'a' would hold both"):
        gsheets.plan(FakeSheet(), rows, {"x": "Site"}, "single")
    # In two logs, the log tells them apart.
    rows = [Row("a", "2026-12", "x", "requests", 1, 1, 1), Row("b", "2026-12", "y", "requests", 1, 1, 1)]
    sheet = FakeSheet()
    single(rows, sheet, same)
    assert [r[:3] for r in sheet.data["Metrics"][1:]] == [["2026-12", "a", "API"], ["2026-12", "b", "API"]]


def test_single_layout_cell_limit_counts_the_whole_tab(monkeypatch):
    existing = [["Date", "Log", "Scope", "Requests", "Coverage"]] + [
        [f"2026-11-{d:02}", "other", "Site", 1, ""] for d in range(1, 21)
    ]
    rows = [Row("a", "2026-12-01", "site", "requests", 1, 1, 1)]
    # 22 rows of 5 columns: the 21 already there and the new one.
    monkeypatch.setattr(gsheets, "MAX_CELLS", 22 * 5)
    gsheets.plan(FakeSheet({"Metrics": existing}), rows, {}, "single")
    monkeypatch.setattr(gsheets, "MAX_CELLS", 22 * 5 - 1)
    with pytest.raises(gsheets.PublishError, match="about 110 cells"):
        gsheets.plan(FakeSheet({"Metrics": existing}), rows, {}, "single")
