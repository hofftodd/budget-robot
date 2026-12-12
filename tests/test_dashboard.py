"""The Dashboard tab: what it shows, the formulas it writes, and the Sheets requests that style it."""

import datetime as dt

import pytest
from test_google_store import FakeService

from budget_robot import dashboard, schema
from budget_robot.drive import MemoryDrive
from budget_robot.pipeline import Pipeline
from budget_robot.sheet import Book, GoogleSheetStore, MemorySheetStore

NOW = dt.datetime(2026, 12, 12, 9, 0)


@pytest.fixture
def filled(fixture_bytes):
    drive = MemoryDrive()
    folders = drive.ensure_folders("Budget Robot")
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    styled = []
    store.style_dashboard = styled.append  # what the Google store would style
    pipeline = Pipeline(drive, book, folders, now=lambda: NOW)
    for name in ("checking.qfx", "card.ofx", "brokerage.qfx", "positions.csv"):
        drive.put(folders.new, name, fixture_bytes(name))
    pipeline.run_once()
    return store, book, styled


def cells(store):
    out = {}
    for i, row in enumerate(store.tabs[schema.DASHBOARD]):
        for j, v in enumerate(row):
            if v != "":
                out[f"{schema.col_letter(j)}{i + 1}"] = v
    return out


def find(grid, text):
    return next(k for k, v in grid.items() if v == text)


def test_tiles_and_tables(filled):
    store, _, styled = filled
    grid = cells(store)
    assert grid["B1"] == "Household dashboard"
    assert grid["B4"] == "NET WORTH"
    # The positions file (Dec 1) is newer than the OFX (Nov 30), so it's the brokerage balance now.
    assert grid["B5"] == pytest.approx(3210.55 + 3670 + 1000 - 812.40)
    assert grid["H5"] == pytest.approx(4670) and grid["H6"] == "Including $1,000 for retirement"
    assert grid["K5"] == pytest.approx(-812.40)
    assert grid["B6"].startswith("Down $")
    # Spending reads the monthly table's last row: this month.
    assert grid["B9"] == "=$J$41"
    assert grid["H41"] == "=EDATE(EOMONTH(TODAY(),-1)+1,0)"
    # Accounts, debts negative; asset classes with shares.
    total = find(grid, "Total")
    row = int(total[1:])
    assert grid[f"E{row}"] == pytest.approx(3210.55 + 3670 + 1000 - 812.40)
    assert "Roth IRA ••7772" in grid.values()
    us = find(grid, "US stocks")
    assert grid[f"K{us[1:]}"] == pytest.approx(2520 / 4670)
    assert len(styled) == 1 and len(styled[0].charts) == 5


def test_formulas_follow_the_header_row(filled):
    store, book, _ = filled
    # Move Transactions' amount column: the formulas follow it.
    header = store.tabs[schema.TRANSACTIONS][0]
    i = header.index("Amount")
    for row in store.tabs[schema.TRANSACTIONS]:
        row.append(row.pop(i))
    book.write_dashboard(NOW)
    grid = cells(store)
    letter = schema.col_letter(len(header) - 1)
    assert f"'Transactions'!${letter}$2:${letter}" in grid["I30"]
    assert "COUNTIFS('Categories'!$A$2:$A,'Transactions'!" in grid["I30"]
    assert grid["J30"].startswith("=ARRAYFORMULA(-SUMPRODUCT(")


def test_income_is_income_categories_and_refunds_net_out_of_spending(filled):
    store, _, _ = filled
    grid = cells(store)
    income, spending = grid["I30"], grid["J30"]
    # Income: only rows whose category is an income kind; a refund in Clothing isn't income.
    assert '"income")>0)*' in income and "transfer" not in income and ">0)*" not in income.split("income")[0]
    # Spending: everything categorized that isn't income or a transfer, netted (no amount>0 / amount<0 split),
    # plus money out with no category yet, like the Budget tab's Uncategorized row.
    t = "'Transactions'!"
    assert "(1-(COUNTIFS(" in spending and '"income")>0))*(1-(COUNTIFS(' in spending and '"transfer")>0))' in spending
    assert f'{t}$G$2:$G="")*({t}$F$2:$F<0))' in spending


def test_payee_text_cant_become_a_formula(filled):
    store, book, _ = filled
    store.update(schema.ACCOUNTS, [(2, {"account": "=IMPORTXML(1)"})])
    book.write_dashboard(NOW)
    assert "'=IMPORTXML(1)" in cells(store).values()


def test_empty_sheet_explains_itself():
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    book.write_dashboard(NOW)
    texts = [v for v in cells(store).values() if isinstance(v, str)]
    assert any(t.startswith("No balances yet") for t in texts)
    assert any(t.startswith("No holdings yet") for t in texts)


def test_requests(filled):
    _, _, styled = filled
    ids = {schema.DASHBOARD: 9, schema.NET_WORTH: 4, schema.BUDGET: 2, schema.TRANSACTIONS: 0, "Mine": 7}
    reqs = dashboard.requests(styled[0], 9, ids, old_charts=[11, 12], old_bandings=[7], old_protections=[3])
    assert reqs[:4] == [
        {"deleteEmbeddedObject": {"objectId": 11}},
        {"deleteEmbeddedObject": {"objectId": 12}},
        {"deleteBanding": {"bandedRangeId": 7}},
        {"deleteProtectedRange": {"protectedRangeId": 3}},
    ]
    protect = reqs[-1]["addProtectedRange"]["protectedRange"]
    assert protect["warningOnly"] and protect["range"] == {"sheetId": 9}
    props = next(r["updateSheetProperties"]["properties"] for r in reqs if "updateSheetProperties" in r)
    assert props["index"] == 0 and props["gridProperties"]["hideGridlines"]
    moves = [r["updateSheetProperties"]["properties"] for r in reqs if "updateSheetProperties" in r]
    # Dashboard, Budget, Net worth, then Transactions near the end; a tab of the user's own isn't moved.
    assert [(m["sheetId"], m["index"]) for m in moves] == [(9, 0), (2, 1), (4, 2), (0, 3)]
    # Back-office tabs like Transactions are hidden; the Dashboard, Budget and Net worth are shown.
    assert [m["hidden"] for m in moves] == [False, False, False, True]
    few = dashboard.requests(styled[0], 9, {schema.DASHBOARD: 9, schema.NET_WORTH: 4})
    moves = [r["updateSheetProperties"]["properties"] for r in few if "updateSheetProperties" in r]
    assert [(m["sheetId"], m["index"]) for m in moves] == [(9, 0), (4, 1)]  # missing tabs leave no gaps
    charts = [r["addChart"]["chart"] for r in reqs if "addChart" in r]
    net = next(c for c in charts if c["spec"]["title"] == "Net worth")
    assert net["spec"]["basicChart"]["chartType"] == "LINE"
    domain = net["spec"]["basicChart"]["domains"][0]["domain"]["sourceRange"]["sources"][0]
    assert domain["sheetId"] == 4  # read from the Net worth tab
    spend = next(c for c in charts if c["spec"]["title"] == "Spent this month vs target")
    assert [s["targetAxis"] for s in spend["spec"]["basicChart"]["series"]] == ["BOTTOM_AXIS"] * 2
    assert spend["position"]["overlayPosition"]["anchorCell"]["sheetId"] == 9


class DashboardSpreadsheets:
    def __init__(self, log):
        self.log = log

    def values(self):
        return self

    def clear(self, **kw):
        return self._call("clear", kw, {})

    def update(self, **kw):
        return self._call("update", kw, {})

    def get(self, **kw):
        sheets = [
            {"properties": {"title": schema.DASHBOARD, "sheetId": 9}, "charts": [{"chartId": 5}]},
            {"properties": {"title": schema.NET_WORTH, "sheetId": 4}},
        ]
        return self._call("meta", kw, {"sheets": sheets})

    def batchUpdate(self, **kw):
        return self._call("batchUpdate", kw, {})

    def _call(self, name, kw, reply):
        from test_google_store import Call

        return Call(self.log, name, kw, reply)


def test_google_store_writes_and_styles(filled):
    _, _, styled = filled
    svc = FakeService([])
    svc._s = DashboardSpreadsheets(svc.log)
    store = GoogleSheetStore(svc, "sheet")
    store.write_grid(schema.DASHBOARD, [["", "Title"], ["", "=1+1", 3]])
    (n1, clear), (n2, update) = svc.log
    assert (n1, clear["range"], n2) == ("clear", "'Dashboard'", "update")
    assert update["valueInputOption"] == "USER_ENTERED"
    assert update["body"]["values"] == [["", "Title", ""], ["", "'=1+1", 3]]  # plain text stays text
    store.style_dashboard(styled[0])
    name, body = svc.log[-1]
    assert name == "batchUpdate"
    assert body["body"]["requests"][0] == {"deleteEmbeddedObject": {"objectId": 5}}


def test_write_grid_never_wipes_a_data_tab():
    store = MemorySheetStore()
    Book(store).ensure_template()
    with pytest.raises(ValueError, match="only for the Dashboard"):
        store.write_grid(schema.TRANSACTIONS, [["x"]])
    svc = FakeService([])
    svc._s = DashboardSpreadsheets(svc.log)
    with pytest.raises(ValueError):
        GoogleSheetStore(svc, "sheet").write_grid(schema.HOLDINGS, [["x"]])
    assert svc.log == []


def test_new_tabs_are_protected_like_the_others():
    from budget_robot.sheet_format import protected_columns

    holdings = schema.TABS[schema.HOLDINGS]
    runs = protected_columns(schema.HOLDINGS, holdings)
    covered = {holdings[j] for a, b in runs for j in range(a, b)}
    assert "asset_class" not in covered and {"value", "symbol", "key"} <= covered
    net_worth = schema.TABS[schema.NET_WORTH]
    assert protected_columns(schema.NET_WORTH, net_worth) == [(0, len(net_worth))]
    acts = schema.TABS[schema.INVESTMENTS]
    assert "notes" not in {acts[j] for a, b in protected_columns(schema.INVESTMENTS, acts) for j in range(a, b)}


def test_home_value_counts_in_the_tiles(filled):
    store, book, _ = filled
    before = cells(store)["B5"]
    store.append(schema.ACCOUNTS, [{"account": "Our home", "type": "Home", "balance": "450000"}])
    drive = MemoryDrive()
    Pipeline(drive, book, drive.ensure_folders("Budget Robot"), now=lambda: NOW).run_once()  # New/ is empty
    grid = cells(store)
    assert grid["B5"] == pytest.approx(before + 450000)
    assert grid["B6"].endswith("; $450,000 of it property")
    # The home is counted for the first time this month, so it isn't shown as a gain.
    assert "(new accounts not counted as a gain)" in grid["B6"]
    assert not grid["B6"].startswith("Up $450,000")
    assert "Our home" in grid.values()
