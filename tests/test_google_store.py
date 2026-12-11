"""GoogleSheetStore against a fake Sheets client that records the calls it gets."""

from decimal import Decimal

from budget_robot.sheet import Formula, GoogleSheetStore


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
        return Call(self.log, "get", kw, {"values": self.data})

    def append(self, **kw):
        return Call(self.log, "append", kw, {"updates": {"updatedRange": "'Transactions'!A7:R8"}})

    def update(self, **kw):
        return Call(self.log, "update", kw, {})

    def batchUpdate(self, **kw):
        return Call(self.log, "values.batchUpdate", kw, {})


class FakeSpreadsheets:
    def __init__(self, log, data):
        self.log, self._values = log, FakeValues(log, data)

    def values(self):
        return self._values

    def get(self, **kw):
        return Call(self.log, "meta", kw, {"sheets": [{"properties": {"title": "Transactions", "sheetId": 1}}]})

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
    assert first == 7
    _, kw = svc.log[-1]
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
