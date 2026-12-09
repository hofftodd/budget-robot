import datetime as dt
import io
from decimal import Decimal

import openpyxl
import pytest

from budget_robot.models import assign_ids
from budget_robot.parsers import ParseError, tabular


def test_csv_with_banner_rows_and_debit_credit(fixture_bytes):
    res = tabular.parse(fixture_bytes("bank.csv"), "bank.csv", {})
    assert res.new_profile
    assert res.profile.date_format == "%m/%d/%Y"
    [st] = res.statements
    amounts = [t.amount for t in st.transactions]
    assert amounts == [Decimal("-64.20"), Decimal("1.12"), Decimal("-5.75"), Decimal("-5.75")]
    assert st.transactions[0].date == dt.date(2026, 12, 1)
    assert st.account.label == "bank"
    assert st.balance == Decimal("3135.97")


def test_identical_rows_get_distinct_but_stable_ids(fixture_bytes):
    ids = []
    for _ in range(2):
        [st] = tabular.parse(fixture_bytes("bank.csv"), "bank.csv", {}).statements
        assign_ids(st.transactions)
        ids.append([t.id for t in st.transactions])
    assert ids[0] == ids[1]
    assert ids[0][2] != ids[0][3]  # two equal coffees on one day stay two rows


def test_known_profile_sets_account_name(fixture_bytes):
    first = tabular.parse(fixture_bytes("bank.csv"), "bank.csv", {})
    first.profile.account = "Joint checking"
    again = tabular.parse(fixture_bytes("bank.csv"), "other-name.csv", {first.profile.fingerprint: first.profile})
    assert not again.new_profile
    assert again.statements[0].account.label == "Joint checking"


def test_mostly_positive_new_layout_needs_sign_check(fixture_bytes):
    with pytest.raises(tabular.SignCheckNeeded) as info:
        tabular.parse(fixture_bytes("card_positive.csv"), "card.csv", {})
    profile = info.value.profile
    profile.negate = True
    res = tabular.parse(fixture_bytes("card_positive.csv"), "card.csv", {profile.fingerprint: profile})
    assert res.statements[0].transactions[0].amount == Decimal("-15.49")
    assert res.statements[0].transactions[3].amount == Decimal("500.00")


def test_unconfirmed_profile_still_blocks(fixture_bytes):
    with pytest.raises(tabular.SignCheckNeeded) as info:
        tabular.parse(fixture_bytes("card_positive.csv"), "card.csv", {})
    profile = info.value.profile
    profile.negate_confirmed = False
    with pytest.raises(tabular.SignCheckNeeded):
        tabular.parse(fixture_bytes("card_positive.csv"), "card.csv", {profile.fingerprint: profile})


def test_html_disguised_as_xls(fixture_bytes):
    [st] = tabular.parse(fixture_bytes("bank_export.xls"), "bank_export.xls", {}).statements
    assert [t.amount for t in st.transactions] == [Decimal("-61.00"), Decimal("-1.00")]


def test_xlsx_with_real_dates():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Statement for Example Bank"])
    ws.append([])
    ws.append(["Date", "Payee", "Amount", "Account"])
    ws.append([dt.datetime(2026, 11, 3), "KROGER", -45.67, "Checking 1234"])
    ws.append([dt.datetime(2026, 11, 4), "PAYROLL", 2500, "Savings 5678"])
    buf = io.BytesIO()
    wb.save(buf)
    res = tabular.parse(buf.getvalue(), "export.xlsx", {})
    labels = sorted(st.account.label for st in res.statements)
    assert labels == ["Account ••1234", "Account ••5678"]
    amounts = sorted(t.amount for st in res.statements for t in st.transactions)
    assert amounts == [Decimal("-45.67"), Decimal("2500")]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("$1,234.56", Decimal("1234.56")),
        ("(12.00)", Decimal("-12.00")),
        ("12.00 CR", Decimal("12.00")),
        ("12.00 DR", Decimal("-12.00")),
        ("", None),
        ("n/a", None),
    ],
)
def test_amounts(raw, expected):
    assert tabular.parse_amount(raw) == expected


def test_unreadable_layout():
    with pytest.raises(ParseError):
        tabular.parse(b"foo,bar\n1,2\n", "x.csv", {})
