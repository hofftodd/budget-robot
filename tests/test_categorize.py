import datetime as dt
from decimal import Decimal

import pytest

from budget_robot.categorize import STATUS_AUTO, STATUS_REVIEW, Rule, categorize, clean_payee
from budget_robot.models import Transaction


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("POS PURCHASE KROGER #0412", "Kroger"),
        ("SQ *BLUE BOTTLE COFFEE", "Blue Bottle Coffee"),
        ("STARBUCKS STORE 10234", "Starbucks Store"),
        ("PURCHASE AUTHORIZED ON 11/02 SHELL OIL 57444 CARD 1234", "Shell Oil"),
        ("ACME CORP PAYROLL", "Acme Corp Payroll"),
        ("Netflix.com", "Netflix.com"),
        # Card descriptors: name, store number, then a street address cut off at 32 characters.
        ("DOLLAR STOP 6147 S HIGHWAY 97 S", "Dollar Stop"),
        ("SQ *KEN'S EXAMPLE BAKE338 NW 21S", "Ken's Example Bake"),
        ("PACIFIC TEES #0644 521 VALLEY CE", "Pacific Tees"),
        ("TST* SENOR TACO - FER1 FERRY BU", "Senor Taco"),
        ("SQ *HAVEN BAGEL &amp; COFF6157", "Haven Bagel & Coff"),
        ("EXAMPLE MOBILE 800-555-0100 - Svc", "Example Mobile"),  # privacy-scan: allow (fictional 555 number)
        ("MONTHLY INSTALLMENTS (9 OF 12)", "Monthly Installments"),
        ("EXAMPLE GAS ••6965 9180 MILL CREEK", "Example Gas"),
        ("ROCKY/PACIFIC  - POWER BILL E", "Rocky/Pacific"),
        ("BLUEBIRD MARKET UNIT UNIT 2-3250", "Bluebird Market"),
    ],
)
def test_clean_payee(raw, expected):
    assert clean_payee(raw) == expected


def test_clean_payee_uses_the_memo_when_the_payee_was_cut_short():
    raw = "Point Of Sale Withdrawal EXAMPLE F"
    memo = "Point Of Sale Withdrawal EXAMPLE FOODS #16 60 NE Main St"
    assert clean_payee(raw, memo) == "Example Foods"
    assert clean_payee("External Deposit EXAMPLE CORP", "External Deposit EXAMPLE CORP PAYROLL - PAYROLL") == (
        "Example Corp Payroll"
    )
    assert clean_payee("Credit Interest", "unrelated memo") == "Credit Interest"


def txn(payee: str, amount: str = "-10") -> Transaction:
    return Transaction(date=dt.date(2026, 12, 1), amount=Decimal(amount), payee_raw=payee, account="Checking")


def test_most_specific_rule_wins():
    rules = [
        Rule("r1", "AMAZON", "contains", "Shopping", "General"),
        Rule("r2", "Amazon Prime", "starts with", "Subscriptions"),
        Rule("r3", "KROGER", "contains", "Food", "Groceries"),
        Rule("r4", "KROGER", "contains", "Transportation", "Fuel", max_amount=Decimal("80"), account="Card"),
    ]
    a, b, c, d = txn("AMAZON MKTPLACE"), txn("AMAZON PRIME*1X2"), txn("KROGER #1"), txn("FOO")
    categorize([a, b, c, d], rules)
    assert (a.category, a.subcategory, a.rule_id) == ("Shopping", "General", "r1")
    assert b.category == "Subscriptions"
    assert c.category == "Food"  # r4 is for another account
    assert a.status == STATUS_AUTO
    assert (d.category, d.status) == ("", STATUS_REVIEW)


def test_amount_limits_use_size():
    rules = [
        Rule("big", "COSTCO", "contains", "Food", min_amount=Decimal("100")),
        Rule("small", "COSTCO", "contains", "Transportation"),
    ]
    big, small = txn("COSTCO", "-150"), txn("COSTCO", "-40")
    categorize([big, small], rules)
    assert big.category == "Food" and small.category == "Transportation"


def test_bad_regex_is_ignored():
    t = txn("X")
    categorize([t], [Rule("r", "([", "regex", "Food")])
    assert t.category == ""
