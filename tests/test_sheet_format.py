from budget_robot import schema
from budget_robot.sheet import GoogleSheetStore
from budget_robot.sheet_format import format_requests


def kinds(reqs):
    return [next(iter(r)) for r in reqs]


def test_transactions_get_formats_dropdowns_and_highlights():
    headers = schema.TABS[schema.TRANSACTIONS]
    reqs = format_requests(schema.TRANSACTIONS, headers, 7, old_rules=2, old_bandings=[11])
    k = kinds(reqs)
    # The old banding and highlights go first, so styling twice doesn't stack.
    assert k[:3] == ["deleteBanding", "deleteConditionalFormatRule", "deleteConditionalFormatRule"]
    assert k.count("addBanding") == 1 and "setBasicFilter" in k

    validations = {
        r["setDataValidation"]["range"]["startColumnIndex"]: r["setDataValidation"]["rule"]
        for r in reqs
        if "setDataValidation" in r
    }
    cat = validations[headers.index("category")]
    assert (
        cat["condition"]["type"] == "ONE_OF_RANGE" and "Categories" in cat["condition"]["values"][0]["userEnteredValue"]
    )
    assert not cat["strict"]
    status = validations[headers.index("status")]["condition"]["values"]
    assert [v["userEnteredValue"] for v in status] == ["auto", "needs review", "reviewed"]

    amount = headers.index("amount")
    fmt = next(
        r["repeatCell"]["cell"]["userEnteredFormat"]
        for r in reqs
        if "repeatCell" in r
        and r["repeatCell"]["range"].get("startColumnIndex") == amount
        and r["repeatCell"]["range"].get("startRowIndex") == 1
    )
    assert fmt["numberFormat"]["type"] == "CURRENCY"

    hidden = [
        r["updateDimensionProperties"]["range"]["startIndex"]
        for r in reqs
        if "updateDimensionProperties" in r and r["updateDimensionProperties"]["properties"].get("hiddenByUser")
    ]
    assert hidden == [headers.index("id"), headers.index("ai_category"), headers.index("rule_id")]
    formulas = [
        r["addConditionalFormatRule"]["rule"]["booleanRule"]["condition"]["values"][0]["userEnteredValue"]
        for r in reqs
        if "addConditionalFormatRule" in r
        and r["addConditionalFormatRule"]["rule"]["booleanRule"]["condition"]["type"] == "CUSTOM_FORMULA"
    ]
    assert f'=${schema.col_letter(headers.index("status"))}2="needs review"' in formulas


def test_columns_are_found_by_name_wherever_they_are():
    headers = ["notes", "amount", "my own column", "status"]
    reqs = format_requests(schema.TRANSACTIONS, headers, 1)
    validations = [r["setDataValidation"]["range"]["startColumnIndex"] for r in reqs if "setDataValidation" in r]
    assert validations == [3]


def test_format_tabs_sends_one_batch():
    log = []

    class Call:
        def __init__(self, name, kw, reply):
            self.name, self.kw, self.reply = name, kw, reply

        def execute(self, **kw):
            log.append((self.name, self.kw))
            return self.reply

    class Values:
        def get(self, **kw):
            tab = kw["range"].split("!")[0].strip("'")
            return Call("get", kw, {"values": [[schema.label(h) for h in schema.TABS[tab]]]})

    class Sheets:
        def values(self):
            return Values()

        def get(self, **kw):
            sheets = [
                {"properties": {"title": schema.BUDGET, "sheetId": 2}, "conditionalFormats": [{}], "bandedRanges": []},
                {"properties": {"title": "My notes", "sheetId": 9}},
            ]
            return Call("meta", kw, {"sheets": sheets})

        def batchUpdate(self, **kw):
            return Call("batchUpdate", kw, {})

    class Service:
        def spreadsheets(self):
            return Sheets()

    assert GoogleSheetStore(Service(), "x").format_tabs() == 1  # your own tabs are left alone
    name, kw = log[-1]
    assert name == "batchUpdate"
    reqs = kw["body"]["requests"]
    assert reqs[0] == {"deleteConditionalFormatRule": {"sheetId": 2, "index": 0}}
    assert all(r[next(iter(r))].get("range", {}).get("sheetId", 2) == 2 for r in reqs)
