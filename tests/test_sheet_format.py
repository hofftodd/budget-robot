from budget_robot import schema
from budget_robot.sheet import GoogleSheetStore
from budget_robot.sheet_format import PROTECT_NOTE, format_requests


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
                {
                    "properties": {"title": schema.BUDGET, "sheetId": 2},
                    "conditionalFormats": [{}],
                    "bandedRanges": [],
                    "protectedRanges": [
                        {"protectedRangeId": 31, "description": PROTECT_NOTE},
                        {"protectedRangeId": 32, "description": "a lock you set yourself"},
                    ],
                },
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
    deleted = [r["deleteProtectedRange"]["protectedRangeId"] for r in reqs if "deleteProtectedRange" in r]
    assert deleted == [31]  # only the worker's own protections are replaced


def _protections(reqs):
    out = []
    for r in reqs:
        if "addProtectedRange" in r:
            p = r["addProtectedRange"]["protectedRange"]
            assert p["warningOnly"] is True and p["description"] == PROTECT_NOTE
            g = p["range"]
            out.append((g["startRowIndex"], g.get("endRowIndex"), g["startColumnIndex"], g["endColumnIndex"]))
    return out


def test_header_rows_and_worker_columns_are_read_only():
    headers = [*schema.TABS[schema.TRANSACTIONS], "my_column"]
    col = {h: j for j, h in enumerate(headers)}
    got = _protections(format_requests(schema.TRANSACTIONS, headers, 7))
    assert got[0] == (0, 1, 0, len(headers))  # the whole header row
    locked = {j for _, _, a, b in got[1:] for j in range(a, b)}
    for h in ("id", "date", "payee", "amount", "payee_raw", "imported_at"):
        assert col[h] in locked
    for h in ("category", "subcategory", "status", "notes", "my_column"):
        assert col[h] not in locked
    # Neighbouring locked columns share one protected range.
    assert got[1] == (1, None, col["id"], col["amount"] + 1)


def test_tabs_that_are_yours_only_lock_the_header():
    headers = schema.TABS[schema.RULES]
    assert _protections(format_requests(schema.RULES, headers, 3)) == [(0, 1, 0, len(headers))]


def test_data_rows_lose_the_header_font_before_column_formats():
    # Rows once written under the header copied its bold white font; every restyle puts dark text back.
    headers = schema.TABS[schema.PAYSTUBS]
    reqs = format_requests(schema.PAYSTUBS, headers, 3)
    cells = [r["repeatCell"] for r in reqs if "repeatCell" in r]
    reset = next(
        c
        for c in cells
        if c["range"].get("startRowIndex") == 1
        and "endColumnIndex" in c["range"]
        and c["range"]["endColumnIndex"] == len(headers)
        and c["range"]["startColumnIndex"] == 0
    )
    assert "endRowIndex" not in reset["range"]
    assert reset["cell"]["userEnteredFormat"]["textFormat"] == {"bold": False}
    assert "textFormat.foregroundColor" in reset["fields"] and "textFormat.bold" in reset["fields"]
    # The muted grey columns come after it, so they aren't undone.
    muted = headers.index("source_file")
    assert cells.index(reset) < next(
        i
        for i, c in enumerate(cells)
        if c["range"].get("startColumnIndex") == muted and c["range"].get("endColumnIndex") == muted + 1
    )
    # No data cell is ever given white text.
    for c in cells:
        if c["range"].get("startRowIndex", 0) >= 1:
            fg = c["cell"]["userEnteredFormat"].get("textFormat", {}).get("foregroundColor")
            assert fg != {"red": 1.0, "green": 1.0, "blue": 1.0}
