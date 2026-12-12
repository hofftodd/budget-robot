"""Insurance deducted from pay becomes spending, balanced by an Income row in a pretend account."""

import datetime as dt
from decimal import Decimal

from test_documents import ScriptedLLM
from test_pdf_pipeline import STUB, Env

from budget_robot import documents as d
from budget_robot import payroll, schema
from budget_robot.categorize import Rule
from budget_robot.sheet import Book, MemorySheetStore

DETAILS = (
    "Federal Income Tax 412.30; Medicare Tax 40.11; Dental Pretax 12.00; Health Savings Acct 150.00; "
    "Wellness Plan 88.25; Opt AD&D 4.10; Opt Life Insurance 20.00; Id Theft Protect 6.50; 401(k) 1,200.00; "
    "Vision Pretax 2.75; Bonus +100.00"
)


def stub_store(details=DETAILS, **extra):
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    row = {"employer": "Example Widgets Inc", "pay_date": "2026-11-14", "net": "2500", "details": details,
           "key": "pkey1", "source_file": "stub.pdf", **extra}  # fmt: skip
    store.append(schema.PAYSTUBS, [row])
    return store, book


def test_parse_details_skips_additions_and_reads_commas():
    got = payroll.parse_details("Roth 1,265.55; Dental Pretax 15.49; Bonus +100.00; junk")
    assert got == [("Roth", Decimal("1265.55")), ("Dental Pretax", Decimal("15.49"))]


def test_defaults_count_insurance_only():
    store, book = stub_store()
    p = payroll.plan(store.read(schema.PAYSTUBS), [], book.categories(), {})
    lines = [(t.payee, t.amount, t.category, t.subcategory) for t in p.new]
    assert lines == [
        ("Dental Pretax", Decimal("-12.00"), "Health", "Health insurance"),
        ("Opt AD&D", Decimal("-4.10"), "Insurance", "Life & disability"),
        ("Opt Life Insurance", Decimal("-20.00"), "Insurance", "Life & disability"),
        ("Id Theft Protect", Decimal("-6.50"), "Insurance", "Umbrella & other"),
        ("Vision Pretax", Decimal("-2.75"), "Health", "Health insurance"),
        ("Example Widgets Inc", Decimal("45.35"), "Income", "Paycheck"),
    ]
    assert {t.account for t in p.new} == {payroll.PAYROLL_ACCOUNT}
    assert sum(t.amount for t in p.new) == 0
    assert all(t.date == dt.date(2026, 11, 14) and t.confidence == "pay stub" for t in p.new)


def test_a_rule_adds_a_line_and_the_income_row_follows():
    store, book = stub_store()
    stubs = store.read(schema.PAYSTUBS)
    first = payroll.plan(stubs, [], book.categories(), {})
    existing = {t.id: t.amount for t in first.new}
    # Running again changes nothing.
    again = payroll.plan(stubs, [], book.categories(), existing)
    assert (again.new, again.withheld_updates) == ([], [])

    rule = Rule("you-wellness", "Wellness Plan", "exact", "Health", "Health insurance", account="Pay stub deductions")
    other = Rule("you-x", "Wellness Plan", "exact", "Shopping", "General & online")  # not for pay stubs: ignored
    later = payroll.plan(stubs, [rule, other], book.categories(), existing)
    assert [(t.payee, t.amount, t.rule_id) for t in later.new] == [("Wellness Plan", Decimal("-88.25"), "you-wellness")]
    assert later.withheld_updates == [(payroll.withheld_id("pkey1"), Decimal("133.60"))]


def test_a_rule_can_leave_a_line_out():
    store, book = stub_store("Dental Pretax 12.00")
    rule = Rule("you-dental", "Dental Pretax", "exact", "Transfer", "", account="Pay stub deductions")
    assert payroll.plan(store.read(schema.PAYSTUBS), [rule], book.categories(), {}).new == []


def test_no_insurance_no_rows():
    store, book = stub_store("Federal Income Tax 412.30; Roth 50.00; HSA 25.00; Health Saving A 10.00")
    assert payroll.plan(store.read(schema.PAYSTUBS), [], book.categories(), {}).new == []


def test_pipeline_adds_deductions_once_and_keeps_them_out_of_matching(make_pdf, fixture_bytes):
    pdf = make_pdf([["Example document text, long enough to count as a page"]])
    stub = {**STUB, "deductions": [{"name": "Dental Pretax", "amount": 10.00}, {"name": "Roth", "amount": 100.0}],
            "gross_pay": 3110.00}  # fmt: skip
    env = Env(ScriptedLLM(d.PAYSTUB, paystub=stub))
    env.drive.put(env.folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    env.drive.put(env.folders.new, "stub.pdf", pdf)
    result = env.pipeline.run_once()
    assert result.deductions == 2
    rows = [t for t in env.rows(schema.TRANSACTIONS) if t["account"] == payroll.PAYROLL_ACCOUNT]
    assert sorted((t["payee"], t["amount"], t["category"]) for t in rows) == [
        ("Acme Corp", "10", "Income"),
        ("Dental Pretax", "-10", "Health"),
    ]
    (p,) = env.rows(schema.PAYSTUBS)
    assert p["status"] == "deposited"  # still matched to the real deposit
    assert env.pipeline.add_paystub_deductions() == 0
    env.pipeline.refresh_subscriptions()
    assert all(s["payee"] != "Dental Pretax" for s in env.rows(schema.SUBSCRIPTIONS))
