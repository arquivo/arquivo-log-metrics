"""`publish`: upsert rows into a Google Sheets spreadsheet.

The spreadsheet is created and shared with the service account by the team; the tool only adds missing tabs,
header columns and rows. Two layouts:

- ``tabs``: one tab per log for its site-wide numbers, one tab per service; one row per period (usually a
  day), keyed by its first column (``Date``, ``Month``, ``Year`` or ``Hour``, written as text, e.g.
  ``2026-12-01``);
- ``single``: one tab for every log and scope; one row per period, log and scope, keyed by the period column,
  ``Log`` and ``Scope`` together.

Then one column per metric, then ``Coverage``. Only those cells are written, so formulas in other columns
stay. Missing columns are added at the end of the header and new rows at the end of the tab. A spreadsheet
holds at most 10 million cells; `plan` refuses to go over that, so choose fewer metrics (``--metrics``) or a
shorter period for large backfills.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from ..config import SITE
from ..metrics import LABELS, SCOPE_ORDER, sort_metrics
from ..reduce import Row

COVERAGE = "Coverage"
LOG_COLUMN = "Log"
SCOPE_COLUMN = "Scope"
SITE_LABEL = "Site"
LAYOUTS = ("tabs", "single")
SINGLE_TAB = "Metrics"
KEY_COLUMN = {4: "Year", 7: "Month", 10: "Date", 13: "Hour"}  # by the length of the period
MAX_CELLS = 10_000_000
BATCH_RANGES = 2_000


class PublishError(ValueError):
    pass


class SheetClient(Protocol):
    def tabs(self) -> list[str]: ...

    def add_tab(self, title: str, rows: int, cols: int) -> None: ...

    def values(self, title: str) -> list[list]: ...

    def write(self, title: str, cells: list[tuple[int, int, object]]) -> None:
        """Write ``(row, col, value)`` cells, 1-based, growing the tab when needed."""
        ...


@dataclass(frozen=True)
class Change:
    tab: str
    row: int
    col: int
    old: object
    new: object

    @property
    def a1(self) -> str:
        return f"{column_letter(self.col)}{self.row}"


def column_letter(col: int) -> str:
    s = ""
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return s


def _norm(v: object) -> str:
    """Cell values as text, so 12, 12.0 and "12" compare equal."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def tab_title(log: str, scope: str, titles: dict[str, str]) -> str:
    return log if scope == SITE else titles.get(scope, scope)


def scope_label(scope: str, titles: dict[str, str]) -> str:
    return SITE_LABEL if scope == SITE else titles.get(scope, scope)


def desired_tabs(
    rows: Iterable[Row], titles: dict[str, str], layout: str = "tabs", single_tab: str = SINGLE_TAB
) -> dict[str, tuple[list[str], int, dict]]:
    """``{tab: (columns, number of key columns, {key: {column: value}})}``, the rows in the order new ones are
    appended. The key is the tuple of the first key columns' values: ``(period,)`` in the ``tabs`` layout,
    ``(period, log, scope label)`` in the ``single`` one."""
    if layout not in LAYOUTS:
        raise PublishError(f"unknown layout {layout!r}; expected one of {', '.join(LAYOUTS)}")
    single = layout == "single"
    by_tab: dict[str, dict] = {}
    owners: dict[tuple[str, ...], tuple[str, str]] = {}
    keys: dict[str, str] = {}
    metrics: dict[str, set[str]] = {}
    log_order: dict[str, int] = {}
    scope_order = {scope: i for i, scope in enumerate(titles, 1)}
    order: dict[str, dict[tuple, tuple]] = {}
    for r in rows:
        key = KEY_COLUMN.get(len(r.period))
        if key is None:
            raise PublishError(f"unexpected period {r.period!r}")
        if single:
            tab, label = single_tab, scope_label(r.scope, titles)
            owner, where = (r.log, label), f"scope {label!r} of {r.log!r}"
            row_key = (r.period, r.log, label)
        else:
            tab = tab_title(r.log, r.scope, titles)
            owner, where = (tab,), f"tab {tab!r}"
            row_key = (r.period,)
        if owners.setdefault(owner, (r.log, r.scope)) != (r.log, r.scope):
            raise PublishError(
                f"{where} would hold both {owners[owner]} and {(r.log, r.scope)}; "
                "give the services distinct titles with --config"
            )
        if keys.setdefault(tab, key) != key:
            raise PublishError(
                f"tab {tab!r} would mix {keys[tab]} and {key} rows; publish one --by at a time"
            )
        row = by_tab.setdefault(tab, {}).get(row_key)
        if row is None:
            row = by_tab[tab][row_key] = dict(zip(_key_columns(key, single), row_key, strict=True))
            log_rank = log_order.setdefault(r.log, len(log_order))
            scope_rank = 0 if r.scope == SITE else scope_order.get(r.scope, len(scope_order) + 1)
            order.setdefault(tab, {})[row_key] = (r.period, log_rank, scope_rank, r.scope)
        row[LABELS.get(r.metric, r.metric)] = r.value
        metrics.setdefault(tab, set()).add(r.metric)
        if r.metric == "requests":
            row[COVERAGE] = (
                ""
                if r.days_measured == r.days_in_period
                else f"incomplete: {r.days_measured}/{r.days_in_period} days"
            )
    out = {}
    for tab, rows_by_key in by_tab.items():
        key_columns = _key_columns(keys[tab], single)
        columns = [
            *key_columns,
            *(LABELS.get(m, m) for m in sort_metrics(metrics[tab], SCOPE_ORDER)),
            COVERAGE,
        ]
        out[tab] = (
            columns,
            len(key_columns),
            {k: rows_by_key[k] for k in sorted(rows_by_key, key=order[tab].get)},
        )
    return out


def _key_columns(period_column: str, single: bool) -> list[str]:
    return [period_column, LOG_COLUMN, SCOPE_COLUMN] if single else [period_column]


def plan(
    client: SheetClient,
    rows: Iterable[Row],
    titles: dict[str, str],
    layout: str = "tabs",
    single_tab: str = SINGLE_TAB,
) -> tuple[list[str], list[Change]]:
    """Tabs to create and cell changes, without writing anything."""
    existing = set(client.tabs())
    new_tabs = []
    changes: list[Change] = []
    cells = 0
    for tab, (columns, n_keys, rows_by_key) in desired_tabs(rows, titles, layout, single_tab).items():
        current = client.values(tab) if tab in existing else []
        if tab not in existing:
            new_tabs.append(tab)
        header = [_norm(v) for v in (current[0] if current else [])]
        col_of = {name: i + 1 for i, name in enumerate(header) if name}
        for name in columns:
            if name not in col_of:
                col_of[name] = len(header) + 1
                header.append(name)
                changes.append(Change(tab, 1, col_of[name], "", name))
        # Rows are found by their key cells wherever they are, so the tab can be sorted or filtered by hand.
        ks = [col_of[name] - 1 for name in columns[:n_keys]]
        row_of = {}
        for i, values in enumerate(current[1:], 2):
            row_of.setdefault(tuple(_norm(values[k]) if k < len(values) else "" for k in ks), i)
        next_row = max(len(current) + 1, 2)
        for key, row in rows_by_key.items():
            if key in row_of:
                r = row_of[key]
                old = current[r - 1]
            else:
                r, old = next_row, []
                next_row += 1
            for name, value in row.items():
                c = col_of[name]
                before = old[c - 1] if c - 1 < len(old) else ""
                if _norm(before) != _norm(value):
                    changes.append(Change(tab, r, c, before, "" if value is None else value))
        cells += (next_row - 1) * len(header)
    if cells > MAX_CELLS:
        raise PublishError(
            f"the published tabs would hold about {cells:,} cells, over the Google Sheets limit of "
            f"{MAX_CELLS:,}; publish fewer metrics (--metrics) or a shorter period"
        )
    return new_tabs, changes


def apply(client: SheetClient, new_tabs: list[str], changes: list[Change]) -> None:
    by_tab: dict[str, list[Change]] = {}
    for ch in changes:
        by_tab.setdefault(ch.tab, []).append(ch)
    for tab in new_tabs:
        cells = by_tab.get(tab, [])
        client.add_tab(
            tab, max((c.row for c in cells), default=1) + 100, max((c.col for c in cells), default=1)
        )
    for tab, cells in by_tab.items():
        client.write(tab, [(c.row, c.col, c.new) for c in cells])


class GspreadClient:
    """`SheetClient` for the Google Sheets API, authenticated with a service-account key file.

    The key file is only passed to google-auth; it is never logged, copied or stored.
    """

    def __init__(self, credentials: str, spreadsheet_id: str):
        try:
            import gspread
        except ImportError:  # pragma: no cover - depends on the environment
            raise PublishError(
                "publish needs the gsheets extra: pip install 'arquivo-log-metrics[gsheets]'"
            ) from None
        self._gspread = gspread
        self._sheet = gspread.service_account(filename=credentials).open_by_key(spreadsheet_id)

    def tabs(self) -> list[str]:
        return [ws.title for ws in self._sheet.worksheets()]

    def add_tab(self, title: str, rows: int, cols: int) -> None:
        self._sheet.add_worksheet(title=title, rows=rows, cols=max(cols, 26))

    def values(self, title: str) -> list[list]:
        option = self._gspread.utils.ValueRenderOption.unformatted
        return self._sheet.worksheet(title).get_values(value_render_option=option)

    def write(self, title: str, cells: list[tuple[int, int, object]]) -> None:
        if not cells:
            return
        ws = self._sheet.worksheet(title)
        rows = max(r for r, _, _ in cells)
        cols = max(c for _, c, _ in cells)
        if rows > ws.row_count or cols > ws.col_count:
            ws.resize(rows=max(rows, ws.row_count), cols=max(cols, ws.col_count))
        ranges = [
            {"range": f"{column_letter(c)}{r}:{column_letter(c + len(vs) - 1)}{r}", "values": [vs]}
            for r, c, vs in runs(cells)
        ]
        for i in range(0, len(ranges), BATCH_RANGES):
            ws.batch_update(
                ranges[i : i + BATCH_RANGES], value_input_option=self._gspread.utils.ValueInputOption.raw
            )


def runs(cells: list[tuple[int, int, object]]) -> list[tuple[int, int, list]]:
    """Cells grouped into ``(row, first column, values)`` runs of adjacent columns, so a new row is one
    range instead of one range per cell."""
    out: list[tuple[int, int, list]] = []
    for r, c, v in sorted(cells, key=lambda x: (x[0], x[1])):
        if out and out[-1][0] == r and out[-1][1] + len(out[-1][2]) == c:
            out[-1][2].append(v)
        else:
            out.append((r, c, [v]))
    return out
