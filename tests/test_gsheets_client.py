"""`GspreadClient` against a fake `gspread` module: no network, no credentials."""

import sys
import types

import pytest

from arquivo_log_metrics.outputs import gsheets


class FakeWorksheet:
    def __init__(self, title, rows=100, cols=26):
        self.title, self.row_count, self.col_count = title, rows, cols
        self.cells: dict[tuple[int, int], object] = {}
        self.batches: list = []

    def get_values(self, value_render_option=None):
        assert value_render_option == "UNFORMATTED_VALUE"
        if not self.cells:
            return []
        rows = max(r for r, _ in self.cells)
        cols = max(c for _, c in self.cells)
        return [[self.cells.get((r, c), "") for c in range(1, cols + 1)] for r in range(1, rows + 1)]

    def resize(self, rows, cols):
        self.row_count, self.col_count = rows, cols

    def batch_update(self, data, value_input_option=None):
        assert value_input_option == "RAW"
        self.batches.append(len(data))
        for item in data:
            start = item["range"].split(":")[0]
            col = sum((ord(ch) - 64) * 26**i for i, ch in enumerate(reversed(start.rstrip("0123456789"))))
            row = int(start[len(start.rstrip("0123456789")) :])
            for j, v in enumerate(item["values"][0]):
                assert row <= self.row_count and col + j <= self.col_count, "write outside the grid"
                self.cells[(row, col + j)] = v


class FakeSpreadsheet:
    def __init__(self):
        self.sheets: dict[str, FakeWorksheet] = {}

    def worksheets(self):
        return list(self.sheets.values())

    def worksheet(self, title):
        return self.sheets[title]

    def add_worksheet(self, title, rows, cols):
        self.sheets[title] = FakeWorksheet(title, rows, cols)


@pytest.fixture
def fake_gspread(monkeypatch):
    spreadsheet = FakeSpreadsheet()
    opened = {}

    def service_account(filename):
        opened["credentials"] = filename
        return types.SimpleNamespace(open_by_key=lambda key: opened.setdefault("key", key) and spreadsheet)

    module = types.SimpleNamespace(
        service_account=service_account,
        utils=types.SimpleNamespace(
            ValueRenderOption=types.SimpleNamespace(unformatted="UNFORMATTED_VALUE"),
            ValueInputOption=types.SimpleNamespace(raw="RAW"),
        ),
    )
    monkeypatch.setitem(sys.modules, "gspread", module)
    return spreadsheet, opened


def rows_for(days: int, scope="site"):
    from datetime import date, timedelta

    from arquivo_log_metrics.reduce import Row

    start = date(2026, 1, 1)
    return [
        Row("arquivo.pt", (start + timedelta(days=i)).isoformat(), scope, m, i, 1, 1)
        for i in range(days)
        for m in ("requests", "bytes_sent")
    ]


def test_client_opens_the_spreadsheet_with_the_key_file(fake_gspread):
    _, opened = fake_gspread
    gsheets.GspreadClient("/secrets/sa.json", "sheet-id")
    assert opened == {"credentials": "/secrets/sa.json", "key": "sheet-id"}


def test_publish_through_the_client(fake_gspread, monkeypatch):
    spreadsheet, _ = fake_gspread
    monkeypatch.setattr(gsheets, "BATCH_RANGES", 50)
    client = gsheets.GspreadClient("sa.json", "id")
    new_tabs, changes = gsheets.plan(client, rows_for(300), {})
    assert new_tabs == ["arquivo.pt"]
    gsheets.apply(client, new_tabs, changes)
    ws = spreadsheet.worksheet("arquivo.pt")
    values = ws.get_values(value_render_option="UNFORMATTED_VALUE")
    assert values[0] == ["Date", "Requests", "Bytes sent", "Coverage"]
    assert values[300][:3] == ["2026-10-27", 299, 299]
    assert ws.row_count >= 301  # grown to fit
    assert ws.batches == [50] * 6 + [1]  # one range per row (and the header), in batches
    # Publishing the same rows again writes nothing.
    assert gsheets.plan(client, rows_for(300), {}) == ([], [])


def test_client_grows_an_existing_tab(fake_gspread):
    spreadsheet, _ = fake_gspread
    spreadsheet.add_worksheet("arquivo.pt", rows=2, cols=2)
    client = gsheets.GspreadClient("sa.json", "id")
    client.write("arquivo.pt", [(5, 30, "x")])
    ws = spreadsheet.worksheet("arquivo.pt")
    assert (ws.row_count, ws.col_count) == (5, 30)
    client.write("arquivo.pt", [])  # nothing to do
    assert client.tabs() == ["arquivo.pt"]
