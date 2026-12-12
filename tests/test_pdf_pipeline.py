"""PDFs through the whole pipeline: bills, pay stubs and statements, matched against bank data."""

import datetime as dt

import pytest
from test_documents import ScriptedLLM, bill, statement

from budget_robot import documents as d
from budget_robot import schema
from budget_robot.documents import DocumentReader
from budget_robot.drive import MemoryDrive
from budget_robot.llm import LLMError
from budget_robot.pipeline import PDF_LLM_TRIES, Pipeline
from budget_robot.sheet import Book, MemorySheetStore

NOW = dt.datetime(2026, 12, 9, 12, 0)

STUB = {
    "employer": "Acme Corp",
    "pay_date": "2026-11-14",
    "period_start": "2026-11-01",
    "period_end": "2026-11-14",
    "gross_pay": 3000.00,
    "taxes": [{"name": "Federal income tax", "amount": 500.00}],
    "deductions": [],
    "other_additions": [],
    "net_pay": 2500.00,
    "ytd_gross": None,
    "ytd_net": None,
}


class Env:
    def __init__(self, llm):
        self.drive = MemoryDrive()
        self.folders = self.drive.ensure_folders("Budget Robot")
        self.store = MemorySheetStore()
        self.book = Book(self.store)
        self.book.ensure_template()
        reader = DocumentReader(llm, categories=self.book.categories) if llm is not None else None
        self.pipeline = Pipeline(self.drive, self.book, self.folders, now=lambda: NOW, reader=reader, ocr=None)

    def rows(self, tab):
        return [r.values for r in self.store.read(tab)]


@pytest.fixture
def pdf(make_pdf):
    return make_pdf([["Example document text, long enough to count as a page"]])


def test_bill_then_payment(pdf, fixture_bytes):
    env = Env(ScriptedLLM(d.BILL, bill=bill()))
    env.drive.put(env.folders.new, "electric.pdf", pdf)
    result = env.pipeline.run_once()
    assert [(f.status, f.message) for f in result.files] == [
        ("imported", "Bill: Example Electric 89.10 due 2026-11-28.")
    ]
    (b,) = env.rows(schema.BILLS)
    assert (b["provider"], b["amount_due"], b["status"], b["due_date"]) == (
        "Example Electric",
        "89.1",
        "unpaid",
        "2026-11-28",
    )
    assert env.drive.list_files(env.folders.new) == []

    # The bank data arrives later: the payment is matched, categorized and becomes a rule.
    env.drive.put(env.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    result = env.pipeline.run_once()
    assert result.matched.bills == 1
    (b,) = env.rows(schema.BILLS)
    assert (b["status"], b["paid_on"]) == ("paid", "2026-11-25")
    txn = next(t for t in env.rows(schema.TRANSACTIONS) if t["payee"] == "Example Electric Co")
    assert b["transaction_id"] == txn["id"]
    assert (txn["category"], txn["subcategory"], txn["status"], txn["confidence"]) == (
        "Utilities",
        "Electric",
        "auto",
        "bill",
    )
    (rule,) = env.rows(schema.RULES)
    assert (rule["pattern"], rule["match_type"], rule["created_by"]) == ("Example Electric Co", "exact", "bill")


def test_same_bill_twice_adds_one_row(make_pdf):
    env = Env(ScriptedLLM(d.BILL, bill=bill()))
    env.drive.put(env.folders.new, "a.pdf", make_pdf([["Example bill text, version one, long enough"]]))
    env.drive.put(env.folders.new, "b.pdf", make_pdf([["Example bill text, version two, long enough"]]))
    result = env.pipeline.run_once()
    assert len(env.rows(schema.BILLS)) == 1
    assert result.files[1].message.startswith("Already in the Sheet")


def test_mortgage_statement_adds_the_loan_as_a_debt(make_pdf):
    mortgage = bill(
        provider="Example Home Loans",
        amount_due=2100.00,
        usage="",
        category="Housing",
        subcategory="Mortgage or rent",
        loan_balance=-250000.00,  # shown either sign; stored as owed
    )
    env = Env(ScriptedLLM(d.BILL, bill=mortgage))
    env.drive.put(env.folders.new, "mortgage.pdf", make_pdf([["Example mortgage statement text, long enough"]]))
    (f,) = env.pipeline.run_once().files
    assert f.message.endswith("Mortgage balance 250,000.00.")
    assert len(env.rows(schema.BILLS)) == 1
    (a,) = env.rows(schema.ACCOUNTS)
    assert (a["account"], a["type"], a["balance"], a["balance_date"], a["source"]) == (
        "Example Home Loans Mortgage ••1234",
        "Mortgage",
        "250000",
        "2026-10-31",
        "pdf",
    )
    nw = env.rows(schema.NET_WORTH)
    assert [(r["month"], r["debts"]) for r in nw] == [
        ("2026-10-31", "-250000"),  # from the statement date, carried forward
        ("2026-11-30", "-250000"),
        ("2026-12-09", "-250000"),
    ]

    # The same statement again (or a re-import) records nothing twice.
    env.drive.put(env.folders.new, "again.pdf", make_pdf([["Example mortgage statement text, again, long enough"]]))
    env.pipeline.run_once()
    assert len(env.rows(schema.ACCOUNTS)) == 1 and len(env.rows(schema.BALANCES)) == 1

    # An ordinary bill has no loan balance and adds no account.
    other = Env(ScriptedLLM(d.BILL, bill=bill()))
    other.drive.put(other.folders.new, "electric.pdf", make_pdf([["Example electric bill text, long enough"]]))
    other.pipeline.run_once()
    assert other.rows(schema.ACCOUNTS) == []


def test_bill_payment_needs_the_name_when_amounts_collide(pdf, fixture_bytes):
    env = Env(ScriptedLLM(d.BILL, bill=bill(provider="Example Water", amount_due=45.67, due_date="2026-11-05")))
    env.drive.put(env.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    env.pipeline.run_once()
    # Kroger's -45.67 is the only candidate, so it's taken as the payment, but not categorized as a utility.
    env.drive.put(env.folders.new, "water.pdf", pdf)
    env.pipeline.run_once()
    (b,) = env.rows(schema.BILLS)
    assert b["status"] == "paid"
    kroger = next(t for t in env.rows(schema.TRANSACTIONS) if t["payee"] == "Kroger")
    assert kroger["category"] == ""
    assert env.rows(schema.RULES) == []


def test_paystub_matched_to_deposit(pdf, fixture_bytes):
    env = Env(ScriptedLLM(d.PAYSTUB, paystub=STUB))
    env.drive.put(env.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    env.drive.put(env.folders.new, "stub.pdf", pdf)
    env.pipeline.run_once()
    (p,) = env.rows(schema.PAYSTUBS)
    assert (p["employer"], p["gross"], p["taxes"], p["net"], p["status"], p["deposited_on"]) == (
        "Acme Corp",
        "3000",
        "500",
        "2500",
        "deposited",
        "2026-11-15",
    )
    pay = next(t for t in env.rows(schema.TRANSACTIONS) if t["payee"] == "Acme Corp Payroll")
    assert (pay["category"], pay["subcategory"], pay["confidence"]) == ("Income", "Paycheck", "pay stub")


def test_pdf_statement_and_qfx_of_the_same_account_dont_double_up(pdf, fixture_bytes):
    txns = [
        ("2026-11-02", "POS KROGER 0412", -45.67),  # the PDF shows the purchase date, a day before it posted
        ("2026-11-15", "ACME CORP PAYROLL", 2500.00),
        ("2026-11-28", "EXAMPLE CHECK 101", -60.00),  # not in the QFX
    ]
    # The PDF names the bank differently from the QFX.
    env = Env(ScriptedLLM(d.BANK, "Example Bank, N.A.", statement=statement(txns)))
    env.drive.put(env.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    env.pipeline.run_once()
    env.drive.put(env.folders.new, "statement.pdf", pdf)
    result = env.pipeline.run_once()
    assert (result.files[0].rows_added, result.files[0].duplicates) == (1, 2)
    # Same account as the QFX (found by its last 4), not a second one.
    assert len(env.rows(schema.ACCOUNTS)) == 1
    added = env.rows(schema.TRANSACTIONS)[-1]
    assert added["account"] == "Example Bank Checking ••6789"
    assert added["id"].startswith("p")

    # And the other way round: a QFX after the PDF skips what the PDF already added.
    env2 = Env(ScriptedLLM(d.BANK, "Example Bank, N.A.", statement=statement(txns)))
    env2.drive.put(env2.folders.new, "statement.pdf", pdf)
    env2.pipeline.run_once()
    env2.book.store.update(schema.ACCOUNTS, [(2, {"account": "Everyday checking"})])
    env2.drive.put(env2.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    env2.pipeline.run_once()
    assert len(env2.rows(schema.ACCOUNTS)) == 1
    amounts = sorted(t["amount"] for t in env2.rows(schema.TRANSACTIONS))
    assert amounts == sorted(["-45.67", "2500", "-60", "-500", "-89.1"])


def test_llm_down_waits_then_fails(pdf):
    class DownLLM:
        def json(self, system, user, schema):
            raise LLMError("LLM server unreachable")

    env = Env(DownLLM())
    env.drive.put(env.folders.new, "bill.pdf", pdf)
    for _ in range(PDF_LLM_TRIES - 1):
        assert [f.status for f in env.pipeline.run_once().files] == ["waiting"]
        assert len(env.drive.list_files(env.folders.new)) == 1
    result = env.pipeline.run_once()
    assert result.files[0].status == "failed"
    assert "couldn't read this PDF" in result.files[0].message
    assert len(env.drive.list_files(env.folders.failed)) == 1


def test_check_failure_goes_to_failed(pdf):
    bad = statement([("2026-11-03", "KROGER", -1.00)], closing=5.00)
    env = Env(ScriptedLLM(d.BANK, statement=bad))
    env.drive.put(env.folders.new, "statement.pdf", pdf)
    result = env.pipeline.run_once()
    assert result.files[0].status == "failed"
    assert "closing balance is 5.00" in result.files[0].message
    assert env.rows(schema.TRANSACTIONS) == []


def test_without_llm_pdfs_wait(pdf):
    env = Env(None)
    env.drive.put(env.folders.new, "bill.pdf", pdf)
    assert env.pipeline.run_once().files == []
    assert len(env.drive.list_files(env.folders.new)) == 1


def test_investment_statement_updates_the_balance(pdf):
    answer = {"account_last4": "4321", "account_type": "brokerage", "period_end": "2026-11-30", "ending_value": 5000}
    env = Env(ScriptedLLM(d.INVESTMENT, investment=answer))
    env.drive.put(env.folders.new, "brokerage.pdf", pdf)
    result = env.pipeline.run_once()
    assert result.files[0].status == "imported"
    (acct,) = env.rows(schema.ACCOUNTS)
    assert (acct["type"], acct["last4"], acct["balance"], acct["balance_date"]) == (
        "Brokerage",
        "4321",
        "5000",
        "2026-11-30",
    )
