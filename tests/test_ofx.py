from decimal import Decimal

import pytest

from budget_robot.parsers import ParseError, kind_of, ofx


def test_sgml_checking(fixture_bytes):
    [st] = ofx.parse(fixture_bytes("checking.qfx"))
    assert st.account.institution == "Example Bank"
    assert st.account.type == "Checking"
    assert st.account.last4 == "6789"
    assert st.account.label == "Example Bank Checking ••6789"
    assert len(st.transactions) == 4
    kroger = st.transactions[0]
    assert kroger.amount == Decimal("-45.67")
    assert kroger.payee_raw == "POS PURCHASE KROGER #0412"
    assert kroger.memo == "11/02 ANYTOWN"
    assert kroger.fitid == "2026110301"
    assert st.transactions[1].amount == Decimal("2500.00")
    assert st.balance == Decimal("3210.55")
    assert str(st.balance_date) == "2026-11-30"
    assert str(st.start) == "2026-11-01"


def test_xml_credit_card(fixture_bytes):
    [st] = ofx.parse(fixture_bytes("card.ofx"))
    assert st.account.type == "Credit card"
    assert st.account.last4 == "9876"
    assert [t.amount for t in st.transactions] == [Decimal("-12.50"), Decimal("500.00")]
    assert st.balance == Decimal("-812.40")


def test_full_account_number_never_kept(fixture_bytes):
    [st] = ofx.parse(fixture_bytes("checking.qfx"))
    for t in st.transactions:
        full = "000" + "123456789"  # the fixture's fake account number; privacy-scan: allow
        assert full[-9:] not in t.account and full[-9:] not in t.account_key


def test_not_ofx():
    with pytest.raises(ParseError):
        ofx.parse(b"Date,Amount\n2026-01-01,1\n")


def test_kinds():
    assert kind_of("x.QBO") == "ofx"
    assert kind_of("x.qfx") == "ofx"
    assert kind_of("x.xls") == "tabular"
    assert kind_of("x.pdf") == "later"
    assert kind_of("x.txt") == "unknown"
    assert kind_of("Statement", "application/vnd.google-apps.spreadsheet") == "tabular"
