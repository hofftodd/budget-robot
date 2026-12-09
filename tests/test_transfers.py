import datetime as dt
from decimal import Decimal

from budget_robot.models import Transaction
from budget_robot.transfers import Candidate, pair_transfers


def t(id_, account, day, amount, payee):
    return Transaction(id=id_, date=dt.date(2026, 11, day), amount=Decimal(amount), payee_raw=payee, account=account)


def test_card_payment_pairs():
    out = t("a", "Checking", 20, "-500", "ONLINE TRANSFER TO CARD 9876")
    pay = t("b", "Card", 21, "500", "AUTOMATIC PAYMENT - THANK YOU")
    changed = pair_transfers([Candidate(out), Candidate(pay)])
    assert len(changed) == 2
    assert out.transfer_id == pay.transfer_id != ""
    assert out.category == pay.category == "Transfer"


def test_no_pair_without_a_hint_or_too_far_apart():
    a = t("a", "Checking", 1, "-50", "BOOKSTORE")
    b = t("b", "Card", 2, "50", "BOOKSTORE REFUND")
    c = t("c", "Checking", 1, "-75", "TRANSFER")
    d = t("d", "Savings", 10, "75", "TRANSFER")
    assert pair_transfers([Candidate(x) for x in (a, b, c, d)]) == []


def test_same_account_never_pairs():
    a = t("a", "Checking", 1, "-50", "TRANSFER")
    b = t("b", "Checking", 1, "50", "TRANSFER")
    assert pair_transfers([Candidate(a), Candidate(b)]) == []


def test_two_old_rows_are_left_alone():
    a = t("a", "Checking", 1, "-50", "TRANSFER")
    b = t("b", "Savings", 1, "50", "TRANSFER")
    assert pair_transfers([Candidate(a, row=2), Candidate(b, row=3)]) == []
