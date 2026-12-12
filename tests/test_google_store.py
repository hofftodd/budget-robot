"""GoogleSheetStore against a fake Sheets client that records the calls it gets."""

from decimal import Decimal

import pytest

from budget_robot.sheet import Formula, GoogleSheetStore, HeaderRowMissing


class Call:
    def __init__(self, log, name, kwargs, reply):
        self.log, self.name, self.kwargs, self.reply = log, name, kwargs, reply

    def execute(self, **kw):
        self.log.append((self.name, self.kwargs))
        return self.reply


class FakeValues:
    def __init__(self, log, data):
        self.log, self.data = log, data

    def get(self, **kw):
        rng = kw.get("range", "")
        values = self.data[:1] if rng.endswith("!1:1") else self.data
        return Call(self.log, "get", kw, {"values": values})

    def update(self, **kw):
        return Call(self.log, "update", kw, {})

    def batchUpdate(self, **kw):
        return Call(self.log, "values.batchUpdate", kw, {})


class FakeSpreadsheets:
    def __init__(self, log, data):
        self.log, self._values = log, FakeValues(log, data)
        self.row_count = 1000

    def values(self):
        return self._values

    def get(self, **kw):
        props = {"title": "Transactions", "sheetId": 1, "gridProperties": {"rowCount": self.row_count}}
        return Call(self.log, "meta", kw, {"sheets": [{"properties": props}]})

    def batchUpdate(self, **kw):
        return Call(self.log, "batchUpdate", kw, {"replies": [{"addSheet": {"properties": {"sheetId": 5}}}]})


class FakeService:
    def __init__(self, data):
        self.log = []
        self._s = FakeSpreadsheets(self.log, data)

    def spreadsheets(self):
        return self._s


def test_read_append_update():
    svc = FakeService([["id", "payee", "amount"], ["h1", "'=X", 1.5], ["h2"]])
    store = GoogleSheetStore(svc, "sheet")
    recs = store.read("Transactions")
    assert [r.row for r in recs] == [2, 3]
    assert recs[0].values == {"id": "h1", "payee": "=X", "amount": "1.5"}
    assert recs[1].values["amount"] == ""

    first = store.append("Transactions", [{"id": "h3", "payee": "=BAD()", "amount": Decimal("-2.10")}])
    assert first == 4  # right after the last used row, worked out from the data
    name, kw = svc.log[-1]
    assert name == "update" and kw["range"] == "'Transactions'!A4"
    assert kw["valueInputOption"] == "USER_ENTERED"
    assert kw["body"]["values"] == [["h3", "'=BAD()", -2.1]]

    store.update("Transactions", [(3, {"amount": Decimal("4"), "payee": Formula("=1+1")})])
    _, kw = svc.log[-1]
    assert kw["body"]["data"] == [
        {"range": "'Transactions'!C3", "values": [[4.0]]},
        {"range": "'Transactions'!B3", "values": [["=1+1"]]},
    ]


def test_add_tab_formats_dates():
    svc = FakeService([])
    store = GoogleSheetStore(svc, "sheet")
    store.add_tab("Accounts", ["account", "balance_date"])
    requests = svc.log[-1][1]["body"]["requests"]
    assert any(r.get("repeatCell", {}).get("range", {}).get("startColumnIndex") == 1 for r in requests)


def test_append_grows_the_grid_when_full():
    svc = FakeService([["id", "payee"], ["h1", "A"], ["h2", "B"]])
    svc._s.row_count = 3
    store = GoogleSheetStore(svc, "sheet")
    assert store.append("Transactions", [{"id": "h3"}, {"id": "h4"}]) == 4
    grow = [kw for name, kw in svc.log if name == "batchUpdate"]
    assert grow[0]["body"]["requests"][0]["appendDimension"]["length"] == 2
    assert svc.log[-1][1]["range"] == "'Transactions'!A4"


def test_nothing_is_written_when_row_1_is_not_the_header():
    # A data row sits in row 1 and the header further down, as after rows were inserted above it.
    svc = FakeService([["p1", "2026-06-04", "Card payment"], ["id", "date", "payee"], ["h1", "2026-01-02", "Shop"]])
    store = GoogleSheetStore(svc, "sheet")
    for attempt in (
        lambda: store.read("Transactions"),
        lambda: store.append("Transactions", [{"id": "h9"}]),
        lambda: store.update("Transactions", [(3, {"payee": "X"})]),
    ):
        with pytest.raises(HeaderRowMissing):
            attempt()
    assert not [name for name, _ in svc.log if name in ("update", "values.batchUpdate", "batchUpdate")]
