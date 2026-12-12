"""Investment statements (OFX, CSV, PDF), holdings, net worth, and tying contributions to bank transfers."""

import datetime as dt
from decimal import Decimal

import pytest
from test_documents import PAGES, ScriptedLLM

from budget_robot import documents as d
from budget_robot import investments as inv
from budget_robot import schema
from budget_robot.documents import CheckFailed, DocumentReader
from budget_robot.drive import MemoryDrive
from budget_robot.models import Holding
from budget_robot.parsers import invest_table, ofx, tabular
from budget_robot.pipeline import Pipeline
from budget_robot.sheet import Book, MemorySheetStore

NOW = dt.datetime(2026, 12, 12, 9, 0)
D = Decimal


@pytest.fixture
def env():
    drive = MemoryDrive()
    folders = drive.ensure_folders("Budget Robot")
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    return drive, folders, store, book, Pipeline(drive, book, folders, now=lambda: NOW)


def rows(store, tab):
    return [r.values for r in store.read(tab)]


# ------------------------------------------------------------------------------------------------ OFX


def test_ofx_brokerage(fixture_bytes):
    (st,) = ofx.parse(fixture_bytes("brokerage.qfx"))
    assert (st.account.institution, st.account.type, st.account.last4) == ("Example Brokerage", "Investment", "5551")
    assert [(h.symbol, h.security_type, h.value) for h in st.holdings] == [
        ("EXTM", "Stock", D("2520.00")),
        ("EXBDX", "Fund", D("4008.00")),
        ("Cash", "Cash", D("7.34")),
    ]
    assert st.holdings[0].name == "EXAMPLE TOTAL MARKET ETF"
    assert (st.balance, st.balance_date, st.holdings_date) == (D("6535.34"), dt.date(2026, 11, 30), st.balance_date)
    assert [(a.action, a.flow, a.amount) for a in st.activity] == [
        ("contribution", "contribution", D("500.00")),
        ("buy", "trade", D("-400.00")),
        ("dividend", "income", D("12.34")),
        ("reinvest", "income", D("8.00")),
        ("fee", "fee", D("-5.00")),
        ("withdrawal", "withdrawal", D("-100.00")),
    ]
    assert st.activity[1].symbol == "EXTM" and st.activity[1].quantity == D("2")


def test_ofx_401k_contributions(fixture_bytes):
    (st,) = ofx.parse(fixture_bytes("retirement.ofx"))
    assert st.account.type == "401(k)"
    # No ticker: the security's id stands in.
    assert [(h.symbol, h.name) for h in st.holdings] == [("EXF000003", "EXAMPLE TARGET DATE 2050 FUND")]
    assert [(a.flow, a.amount, a.description) for a in st.activity] == [
        ("contribution", D("400.00"), "Contribution (pretax)"),
        ("contribution", D("200.00"), "Contribution (match)"),
    ]


def test_bank_ofx_still_reads(fixture_bytes):
    (st,) = ofx.parse(fixture_bytes("checking.qfx"))
    assert st.holdings == [] and st.activity == [] and len(st.transactions) == 4


# ------------------------------------------------------------------------------------------------ CSV


def test_positions_csv(fixture_bytes):
    res = tabular.parse(fixture_bytes("positions.csv"), "positions.csv", {}, today=dt.date(2026, 12, 12))
    assert not res.new_profile
    taxable, roth = res.statements
    assert (taxable.account.last4, taxable.account.type, roth.account.type) == ("5551", "Investment", "Roth IRA")
    assert taxable.match_by_last4
    # The money market fund is cash; the pending line and footnotes are skipped.
    assert [(h.symbol, h.security_type, h.value, h.cost_basis) for h in taxable.holdings] == [
        ("EXTM", "Stock", D("2520.00"), D("2000.00")),
        ("EXINX", "Fund", D("1000.00"), D("900.00")),
        ("EXMXX", "Cash", D("150.00"), None),
    ]
    # "Date downloaded" under the table is the as-of date.
    assert (taxable.balance, taxable.holdings_date) == (D("3670.00"), dt.date(2026, 12, 1))


def test_positions_date_from_file_name_or_today():
    data = b"Symbol,Description,Quantity,Market Value\nEXTM,EXAMPLE ETF,1,100\n"
    (st,) = tabular.parse(data, "positions_2026-11-30.csv", {}, today=dt.date(2026, 12, 12)).statements
    assert st.holdings_date == dt.date(2026, 11, 30)
    (st,) = tabular.parse(data, "positions.csv", {}, today=dt.date(2026, 12, 12)).statements
    assert st.holdings_date == dt.date(2026, 12, 12)


def test_activity_csv(fixture_bytes):
    (st,) = tabular.parse(fixture_bytes("activity.csv"), "activity.csv", {}).statements
    assert st.account.last4 == "5551"
    assert [(a.date.day, a.action, a.flow, a.amount) for a in st.activity] == [
        (1, "contribution", "contribution", D("250.00")),
        (2, "buy", "trade", D("-210.00")),
        (3, "dividend", "income", D("4.10")),
        (3, "reinvest", "trade", D("-4.10")),  # the dividend row already counted the income
        (5, "sell", "trade", D("100.00")),
    ]


@pytest.mark.parametrize(
    ("text", "amount", "expected"),
    [
        ("MONEYLINK TRANSFER", D("-50"), ("withdrawal", "withdrawal")),
        ("Journaled cash", D("50"), ("contribution", "contribution")),
        ("Interest earned", D("1.2"), ("interest", "income")),
        ("Qualified Dividend", D("3"), ("dividend", "income")),
        ("Reinvest Shares", D("3"), ("reinvest", "income")),
        ("Advisory fee", D("-9"), ("fee", "fee")),
        ("Stock split", D("0"), ("other", "other")),
    ],
)
def test_activity_classification(text, amount, expected):
    action, flow, _ = invest_table.classify(text, amount)
    assert (action, flow) == expected


def test_bank_csv_is_not_taken_for_investments(fixture_bytes):
    res = tabular.parse(fixture_bytes("bank.csv"), "bank.csv", {})
    assert res.new_profile and res.statements[0].transactions


# ------------------------------------------------------------------------------------------------ PDF


def holding(symbol, value, kind="fund"):
    return {
        "symbol": symbol,
        "name": f"Example {symbol}",
        "quantity": 10,
        "price": value / 10,
        "value": value,
        "cost_basis": None,
        "security_type": kind,
        "account_last4": "",
    }


def investment_answer(**over):
    answer = {
        "account_last4": "4321",
        "account_type": "IRA",
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "ending_value": 1500.00,
        "contributions": 100.00,
        "withdrawals": None,
        "income": 2.50,
        "fees": None,
        "holdings": [holding("EXTM", 1000.00), holding("", 500.00, "cash")],
        "other_accounts": [],
    }
    answer.update(over)
    return answer


def test_pdf_holdings_and_totals():
    doc = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=investment_answer())).read(PAGES)
    (st,) = doc.statements
    assert [(h.symbol, h.security_type, h.value) for h in st.holdings] == [
        ("EXTM", "Fund", D("1000.00")),
        ("Cash", "Cash", D("500.00")),
    ]
    assert st.holdings_date == dt.date(2026, 11, 30)
    assert [(a.action, a.flow, a.amount) for a in st.activity] == [
        (d.STATEMENT_TOTAL, "contribution", D("100.00")),
        (d.STATEMENT_TOTAL, "income", D("2.50")),
    ]
    assert "2 holding(s)" in doc.summary


def test_pdf_statement_with_two_accounts(env, make_pdf):
    roth = {
        "account_last4": "7001",
        "account_type": "Roth IRA",
        "beginning_value": 400.00,
        "ending_value": 450.00,
        "contributions": None,
        "withdrawals": None,
        "income": 5.00,
        "fees": None,
        "holdings": [],
    }
    # The reader lists the Roth's position with the first account's, tagged with the Roth's last 4.
    answer = investment_answer(
        holdings=[
            holding("EXTM", 1000.00),
            holding("", 500.00, "cash"),
            {**holding("EXBDX", 450.00), "account_last4": "7001"},
        ],
        other_accounts=[
            roth,
            {**roth, "account_last4": "7002", "beginning_value": 0, "ending_value": 0, "income": None},
        ],
    )
    doc = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=answer)).read(PAGES)
    assert len(doc.statements) == 2  # the empty account listed at $0 isn't one worth adding
    ira, roth_st = doc.statements
    assert (ira.account.type, ira.account.last4, ira.balance, len(ira.holdings)) == ("IRA", "4321", D("1500.00"), 2)
    assert (roth_st.account.type, roth_st.account.last4, roth_st.balance) == ("Roth IRA", "7001", D("450.00"))
    assert [h.symbol for h in roth_st.holdings] == ["EXBDX"]
    assert roth_st.opening_balance == D("400.00")
    assert "2 accounts, value 1,950.00" in doc.summary

    drive, folders, store, book, _ = env
    reader = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=answer))
    pipeline = Pipeline(drive, book, folders, now=lambda: NOW, reader=reader, ocr=None)
    drive.put(folders.new, "statement.pdf", make_pdf([["Example investment statement text, long enough to count"]]))
    pipeline.run_once()
    assert [(a["type"], a["last4"], a["balance"]) for a in rows(store, schema.ACCOUNTS)] == [
        ("IRA", "4321", "1500"),
        ("Roth IRA", "7001", "450"),
    ]
    assert len(rows(store, schema.HOLDINGS)) == 3
    assert {a["account"] for a in rows(store, schema.INVESTMENTS)} == {
        a["account"] for a in rows(store, schema.ACCOUNTS)
    }


def test_pdf_second_account_on_later_pages():
    # The Roth IRA's section is in a later chunk: the first chunk knows only the first account.
    first = investment_answer()
    later = {
        "holdings": [holding("EXBDX", 450.00)],  # untagged: the section these pages begin
        "other_accounts": [
            {
                "account_last4": "7001",
                "account_type": "Roth IRA",
                "beginning_value": None,
                "ending_value": 450.00,
                "contributions": None,
                "withdrawals": None,
                "income": None,
                "fees": None,
                "holdings": [],
            },
            {**investment_answer(), "other_accounts": None},  # the first account mentioned again: ignored
        ],
    }
    llm = ScriptedLLM(d.INVESTMENT, investment=first, holdings=later)
    ira, roth = DocumentReader(llm, chunk_chars=10).read(["page one text", "page fourteen text"]).statements
    assert (ira.balance, [h.symbol for h in ira.holdings]) == (D("1500.00"), ["EXTM", "Cash"])
    assert (roth.account.last4, [h.symbol for h in roth.holdings]) == ("7001", ["EXBDX"])
    assert "IRA ••4321" in llm.prompts[-1]


def test_pdf_holdings_must_add_up():
    bad = investment_answer(ending_value=2500.00)
    with pytest.raises(CheckFailed, match=r"add up to 1,500\.00"):
        DocumentReader(ScriptedLLM(d.INVESTMENT, investment=bad)).read(PAGES)
    # Rounded to the dollar is fine.
    ok = investment_answer(ending_value=1500.40)
    assert DocumentReader(ScriptedLLM(d.INVESTMENT, investment=ok)).read(PAGES).statements[0].holdings


def test_pdf_holdings_on_later_pages():
    first = investment_answer(holdings=[holding("EXTM", 1000.00)])
    llm = ScriptedLLM(d.INVESTMENT, investment=first, holdings={"holdings": [holding("EXBDX", 500.00)]})
    reader = DocumentReader(llm, chunk_chars=10)
    (st,) = reader.read(["page one text", "page two text"]).statements
    assert [h.symbol for h in st.holdings] == ["EXTM", "EXBDX"]


# ------------------------------------------------------------------------------------------------ pipeline


def test_import_brokerage(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "brokerage.qfx", fixture_bytes("brokerage.qfx"))
    result = pipeline.run_once()
    (f,) = result.files
    assert f.status == "imported" and f.rows_added == 0
    assert "6 investment activity row(s) added" in f.message and "3 holding(s) updated" in f.message

    holdings = rows(store, schema.HOLDINGS)
    assert [(h["symbol"], h["asset_class"], h["value"]) for h in holdings] == [
        ("EXBDX", "Bonds", "4008"),
        ("EXTM", "US stocks", "2520"),
        ("Cash", "Cash", "7.34"),
    ]
    assert holdings[0]["account"] == "Example Brokerage Investment ••5551"
    acts = rows(store, schema.INVESTMENTS)
    assert [a["flow"] for a in acts] == ["contribution", "trade", "income", "income", "fee", "withdrawal"]
    assert all(a["id"].startswith("i") for a in acts)
    (bal,) = rows(store, schema.BALANCES)
    assert (bal["date"], bal["balance"]) == ("2026-11-30", "6535.34")
    nw = rows(store, schema.NET_WORTH)
    assert [(r["month"], r["investments"], r["net_worth"]) for r in nw] == [
        ("2026-11-30", "6535.34", "6535.34"),
        ("2026-12-12", "6535.34", "6535.34"),
    ]
    assert schema.DASHBOARD in store.tab_names()

    # The same activity again, from another file: nothing doubles.
    drive.put(folders.new, "brokerage-again.qfx", fixture_bytes("brokerage.qfx") + b"\n")
    (f,) = pipeline.run_once().files
    assert f.duplicates == 6 and len(rows(store, schema.INVESTMENTS)) == 6
    assert len(rows(store, schema.BALANCES)) == 1


def test_workplace_plan_history(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    (st,) = tabular.parse(fixture_bytes("plan_history.csv"), "transactionHistory.csv", {}).statements
    assert (st.account.type, st.account.last4) == ("401(k)", "5501")  # a plan export doesn't say 401(k)
    assert [(a.action, a.flow, a.amount) for a in st.activity] == [
        ("contribution", "contribution", D("337.48")),
        ("contribution", "contribution", D("1196.05")),
        ("exchange", "trade", D("-68882.64")),
        ("exchange", "trade", D("68882.64")),
        ("realized gain/loss", "other", D("-573.96")),
        ("fee", "fee", D("-3.00")),
    ]
    assert st.activity[0].security == "EXAMPLE TARGET 2030" and st.activity[1].quantity == D("30.906")

    # The 401(k) came in from a statement that showed no account number: the history joins it.
    store.append(
        schema.ACCOUNTS,
        [
            {
                "account": "Example Funds 401(k)",
                "institution": "Example Funds",
                "type": "401(k)",
                "balance": "1000",
                "balance_date": "2026-12-09",
                "source": "pdf",
                "key": "Example Funds|401(k)|",
            }
        ],
    )
    drive.put(folders.new, "transactionHistory.csv", fixture_bytes("plan_history.csv"))
    (f,) = pipeline.run_once().files
    assert (f.status, f.rows_added) == ("imported", 0)
    assert rows(store, schema.TRANSACTIONS) == []  # none of it is bank activity
    assert len(rows(store, schema.ACCOUNTS)) == 1
    acts = rows(store, schema.INVESTMENTS)
    assert len(acts) == 6 and {a["account"] for a in acts} == {"Example Funds 401(k)"}


def test_robo_advisor_activity_named_in_words(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    sts = tabular.parse(fixture_bytes("robo_activity.csv"), "activity_csv_export.csv", {}).statements
    by = {st.account.type: st for st in sts}
    assert set(by) == {"Roth IRA", "IRA", "Investment", "Savings"}
    assert [(a.action, a.flow, a.amount, a.symbol) for a in by["Roth IRA"].activity] == [
        ("contribution", "contribution", D("500.00"), ""),
        ("trade", "trade", D("146.80"), "EXTM"),
    ]
    # Every amount in the file is positive: money out is made negative.
    (w,) = by["Investment"].activity
    assert (w.action, w.flow, w.amount) == ("withdrawal", "withdrawal", D("-250.00"))

    # Accounts from statements, one of each kind: the export's rows join them.
    for kind, last4 in (("IRA", "4321"), ("Roth IRA", "7001"), ("Brokerage", "5552")):
        store.append(
            schema.ACCOUNTS,
            [
                {
                    "account": f"Example Robo {kind} ••{last4}",
                    "institution": "Example Robo",
                    "type": kind,
                    "last4": last4,
                    "balance": "1000",
                    "balance_date": "2026-12-09",
                    "source": "pdf",
                    "key": f"Example Robo|{kind}|{last4}",
                }
            ],
        )
    drive.put(folders.new, "activity_csv_export.csv", fixture_bytes("robo_activity.csv"))
    (f,) = pipeline.run_once().files
    assert f.status == "imported" and rows(store, schema.TRANSACTIONS) == []
    acts = rows(store, schema.INVESTMENTS)
    assert sorted({a["account"] for a in acts}) == [
        "Cash Reserve",  # a cash account of its own, not one of the investment accounts
        "Example Robo Brokerage ••5552",
        "Example Robo IRA ••4321",
        "Example Robo Roth IRA ••7001",
    ]


def test_export_reuses_the_ofx_account(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "brokerage.qfx", fixture_bytes("brokerage.qfx"))
    pipeline.run_once()
    store.update(schema.HOLDINGS, [(2, {"asset_class": "Bonds (core)"})])  # your own class for EXBDX
    drive.put(folders.new, "positions.csv", fixture_bytes("positions.csv"))
    pipeline.run_once()

    accounts = rows(store, schema.ACCOUNTS)
    assert [(a["account"], a["type"]) for a in accounts] == [
        ("Example Brokerage Investment ••5551", "Investment"),
        ("Roth IRA ••7772", "Roth IRA"),
    ]
    by_account = {}
    for h in rows(store, schema.HOLDINGS):
        by_account.setdefault(h["account"], []).append((h["symbol"], h["asset_class"]))
    # The newer positions replaced the OFX ones for that account; your class for EXBDX followed the symbol.
    assert by_account["Example Brokerage Investment ••5551"] == [
        ("EXTM", "US stocks"),
        ("EXINX", "International stocks"),
        ("EXMXX", "Cash"),
    ]
    assert by_account["Roth IRA ••7772"] == [("EXBDX", "Bonds (core)")]
    nw = rows(store, schema.NET_WORTH)[-1]
    assert (nw["investments"], nw["retirement"], nw["net_worth"]) == ("3670", "1000", "4670")


def test_older_holdings_dont_replace_newer(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "positions.csv", fixture_bytes("positions.csv"))
    pipeline.run_once()
    drive.put(folders.new, "brokerage.qfx", fixture_bytes("brokerage.qfx"))  # as of Nov 30, older
    pipeline.run_once()
    symbols = [h["symbol"] for h in rows(store, schema.HOLDINGS) if h["account"] == "Investment ••5551"]
    assert symbols == ["EXTM", "EXINX", "EXMXX"]
    # Its balance still goes into the history.
    assert len(rows(store, schema.BALANCES)) == 3


CHECKING = b"""<OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>Example Bank</FI></SONRS></SIGNONMSGSRSV1>
<BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><ACCTID>CHK-0222<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20261101<DTEND>20261130>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261102<TRNAMT>-500.00<FITID>c1<NAME>EXAMPLE BROKERAGE MONEYLINE</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261130<TRNAMT>100.00<FITID>c2<NAME>EXAMPLE BROKERAGE DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261110<TRNAMT>-500.00<FITID>c3<NAME>RENT</STMTTRN>
</BANKTRANLIST><LEDGERBAL><BALAMT>2000.00<DTASOF>20261130</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


def test_contributions_tie_to_bank_transfers(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "checking.ofx", CHECKING)
    drive.put(folders.new, "brokerage.qfx", fixture_bytes("brokerage.qfx"))
    pipeline.run_once()
    txns = {t["payee_raw"]: t for t in rows(store, schema.TRANSACTIONS)}
    out, back, rent = (
        txns["EXAMPLE BROKERAGE MONEYLINE"],
        txns["EXAMPLE BROKERAGE DEPOSIT"],
        txns["RENT"],
    )
    assert (out["category"], out["subcategory"], out["confidence"]) == (
        "Savings & investing",
        "Brokerage",
        "investment",
    )
    assert back["category"] == "Savings & investing"
    assert rent["category"] == ""  # same amount, but 8 days from the contribution
    acts = {a["flow"]: a for a in rows(store, schema.INVESTMENTS)}
    assert acts["contribution"]["transaction_id"] == out["id"]
    assert acts["withdrawal"]["transaction_id"] == back["id"]


# ------------------------------------------------------------------------------------------------ net worth


def test_net_worth_works_back_and_signs_debts():
    checking = inv.AccountHistory(
        "Checking",
        inv.GROUP_CASH,
        snapshots=[(dt.date(2026, 11, 30), D("1000"))],
        transactions=[
            (dt.date(2026, 10, 5), D("-50")),
            (dt.date(2026, 11, 3), D("-200")),
            (dt.date(2026, 12, 2), D("75")),
        ],
    )
    card = inv.AccountHistory("Card", inv.GROUP_DEBTS, snapshots=[(dt.date(2026, 11, 30), D("300"))])  # shown positive
    ira = inv.AccountHistory("IRA", inv.GROUP_RETIREMENT, snapshots=[(dt.date(2026, 11, 30), D("5000"))])
    rows_ = inv.net_worth_by_month([checking, card, ira], dt.date(2026, 12, 12))
    assert [r.month for r in rows_] == [dt.date(2026, 10, 31), dt.date(2026, 11, 30), dt.date(2026, 12, 12)]
    october, november, december = rows_
    # October is worked back from November's balance through November's transactions.
    assert (october.cash, october.debts, october.retirement, october.estimated) == (D("1200"), 0, 0, ["Checking"])
    assert (november.cash, november.debts, november.net_worth) == (D("1000"), D("-300"), D("5700"))
    # After the statement: carried forward with the transactions since.
    assert (december.cash, december.estimated) == (D("1075"), [])


def test_net_worth_change_leaves_out_accounts_counted_for_the_first_time():
    savings = inv.AccountHistory("Savings", inv.GROUP_CASH, snapshots=[(dt.date(2026, 10, 31), D("1000"))])
    savings.snapshots.append((dt.date(2026, 11, 30), D("1100")))
    ira = inv.AccountHistory("IRA", inv.GROUP_RETIREMENT, snapshots=[(dt.date(2026, 11, 30), D("5000"))])
    october, november = inv.net_worth_by_month([savings, ira], dt.date(2026, 11, 30))
    assert (october.change, october.new_accounts) == (None, [])
    # Net worth rose 5,100, but only 100 of it is a change: the IRA's statement is simply new.
    assert (november.net_worth - october.net_worth, november.change, november.new_accounts) == (
        D("5100"),
        D("100"),
        ["IRA"],
    )


def test_pdf_beginning_value_adds_history(env, make_pdf):
    drive, folders, store, book, _ = env
    answer = investment_answer(beginning_value=1400.00)
    reader = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=answer))
    (st,) = reader.read(PAGES).statements
    assert (st.opening_balance, st.opening_date) == (D("1400.00"), dt.date(2026, 10, 31))
    pipeline = Pipeline(drive, book, folders, now=lambda: NOW, reader=reader, ocr=None)
    drive.put(folders.new, "statement.pdf", make_pdf([["Example investment statement text, long enough to count"]]))
    pipeline.run_once()
    assert sorted((b["date"], b["balance"]) for b in rows(store, schema.BALANCES)) == [
        ("2026-10-31", "1400"),
        ("2026-11-30", "1500"),
    ]
    nw = rows(store, schema.NET_WORTH)
    assert [(r["month"], r["retirement"], r["change"]) for r in nw][:2] == [
        ("2026-10-31", "1400", ""),
        ("2026-11-30", "1500", "100"),
    ]
    # No beginning value shown: nothing made up.
    (st,) = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=investment_answer())).read(PAGES).statements
    assert st.opening_balance is None


def test_group_of():
    assert inv.group_of("Credit card") == inv.GROUP_DEBTS
    assert inv.group_of("roth ira") == inv.GROUP_RETIREMENT
    assert inv.group_of("") == inv.GROUP_CASH
    assert inv.group_of("", has_holdings=True) == inv.GROUP_INVESTMENTS
    assert inv.group_of("Home") == inv.GROUP_PROPERTY
    assert inv.group_of("Mortgage") == inv.GROUP_DEBTS


def test_home_value_typed_into_accounts(env):
    _, _, store, book, pipeline = env
    # You add two rows to Accounts by hand: the home's value and the mortgage no statement covers.
    store.append(
        schema.ACCOUNTS, [{"account": "Our home", "type": "Home", "balance": "450,000", "balance_date": "2026-11-15"}]
    )
    store.append(schema.ACCOUNTS, [{"account": "Mortgage", "type": "Mortgage", "balance": "300000"}])
    pipeline.run_once()  # nothing in New/, but the values are picked up

    accounts = rows(store, schema.ACCOUNTS)
    assert [(a["key"], a["source"], a["balance_date"]) for a in accounts] == [
        ("manual|our-home", "you", "2026-11-15"),
        ("manual|mortgage", "you", "2026-12-12"),  # no date: today
    ]
    assert [(b["account"], b["date"], b["balance"]) for b in rows(store, schema.BALANCES)] == [
        ("Our home", "2026-11-15", "450000"),
        ("Mortgage", "2026-12-12", "300000"),
    ]
    nw = rows(store, schema.NET_WORTH)
    assert [(r["month"], r["property"], r["debts"], r["net_worth"]) for r in nw] == [
        ("2026-11-30", "450000", "0", "450000"),
        ("2026-12-12", "450000", "-300000", "150000"),
    ]

    # A new value for the same day replaces the old one; a later date adds to the history.
    store.update(schema.ACCOUNTS, [(2, {"balance": "455000"})])
    pipeline.run_once()
    assert [b["balance"] for b in rows(store, schema.BALANCES)] == ["455000", "300000"]
    store.update(schema.ACCOUNTS, [(2, {"balance": "460000", "balance_date": "2026-12-01"})])
    pipeline.run_once()
    assert len(rows(store, schema.BALANCES)) == 3
    assert rows(store, schema.NET_WORTH)[-1]["property"] == "460000"

    # Nothing changed: Net worth isn't rebuilt.
    assert book.sync_manual_accounts(NOW.date(), NOW) is False


def test_balance_history_row_you_add_by_name(env):
    _, _, store, _, pipeline = env
    store.append(
        schema.ACCOUNTS, [{"account": "Our home", "type": "Home", "balance": "450000", "balance_date": "2026-12-01"}]
    )
    store.append(schema.BALANCES, [{"date": "2026-06-30", "account": "Our home", "balance": "430000"}])
    pipeline.run_once()
    nw = rows(store, schema.NET_WORTH)
    assert (nw[0]["month"], nw[0]["property"]) == ("2026-06-30", "430000")
    assert nw[-1]["property"] == "450000"


def test_net_worth_adds_the_property_column_to_an_older_sheet(env):
    _, _, store, book, _ = env
    old = [schema.label(k) for k in schema.TABS[schema.NET_WORTH] if k != "property"]
    store.set_header_cells(schema.NET_WORTH, old)
    book.write_net_worth(NOW.date())
    assert store.headers(schema.NET_WORTH) == schema.TABS[schema.NET_WORTH]


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("EXAMPLE TOTAL BOND MARKET INDEX", "Fund", "Bonds"),
        ("EXAMPLE TARGET RETIREMENT 2050", "Fund", "Target date"),
        ("EXAMPLE DEVELOPED MARKETS ETF", "Stock", "International stocks"),
        ("EXAMPLE GOVERNMENT MONEY MARKET", "Fund", "Cash"),
        ("EXAMPLE CORP", "Stock", "US stocks"),
        ("EXAMPLE CALL OPTION", "Option", "Other"),
    ],
)
def test_guess_asset_class(name, kind, expected):
    assert inv.guess_asset_class(Holding(symbol="X", name=name, value=D(1), security_type=kind)) == expected


def test_pdf_totals_only_when_no_export_covers_the_period(fixture_bytes, make_pdf):
    answer = investment_answer(
        account_last4="5551",
        account_type="brokerage",
        period_start="2026-12-01",
        period_end="2026-12-10",
        ending_value=1500.00,
    )
    pdf = make_pdf([["Example investment statement text, long enough to count as a page"]])

    def run(with_export):
        drive = MemoryDrive()
        folders = drive.ensure_folders("Budget Robot")
        store = MemorySheetStore()
        book = Book(store)
        book.ensure_template()
        reader = DocumentReader(ScriptedLLM(d.INVESTMENT, investment=answer))
        pipeline = Pipeline(drive, book, folders, now=lambda: NOW, reader=reader, ocr=None)
        if with_export:
            drive.put(folders.new, "activity.csv", fixture_bytes("activity.csv"))
            pipeline.run_once()
        drive.put(folders.new, "statement.pdf", pdf)
        pipeline.run_once()
        return store

    alone = run(with_export=False)
    assert [(a["action"], a["flow"], a["amount"]) for a in rows(alone, schema.INVESTMENTS)] == [
        ("statement total", "contribution", "100"),
        ("statement total", "income", "2.5"),
    ]
    assert len(rows(alone, schema.HOLDINGS)) == 2

    # The export arriving after the PDF: the totals are set aside, so nothing counts twice.
    later = run(with_export=False)
    later_book = Book(later)
    later.append(
        schema.INVESTMENTS,
        [
            {
                "date": "2026-12-05",
                "account": rows(later, schema.INVESTMENTS)[0]["account"],
                "action": "contribution",
                "flow": "contribution",
                "amount": "100",
                "id": "iexample",
            }
        ],
    )
    assert later_book.supersede_statement_totals() == 2
    assert [a["flow"] for a in rows(later, schema.INVESTMENTS)] == ["other", "other", "contribution"]
    assert later_book.supersede_statement_totals() == 0

    both = run(with_export=True)
    acts = rows(both, schema.INVESTMENTS)
    assert len(acts) == 5 and "statement total" not in {a["action"] for a in acts}
    # The PDF's account is the export's (same last 4).
    assert len(rows(both, schema.ACCOUNTS)) == 1
