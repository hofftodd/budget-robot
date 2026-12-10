import datetime as dt
from decimal import Decimal

from budget_robot import schema
from budget_robot.models import Transaction
from budget_robot.recurring import find_recurring
from budget_robot.sheet import Book, MemorySheetStore


def charge(payee, day, amount, category=""):
    return Transaction(
        date=day, amount=-Decimal(amount), payee_raw=payee, payee=payee, account="Card", category=category
    )


def monthly(payee, amount, start, n, category=""):
    day = start
    out = []
    for _ in range(n):
        out.append(charge(payee, day, amount, category))
        month = day.month % 12 + 1
        day = day.replace(year=day.year + (day.month == 12), month=month)
    return out


def test_monthly_streaming_with_price_increase():
    txns = monthly("Streamflix", "15.49", dt.date(2026, 1, 5), 10, "Entertainment")
    txns.append(charge("Streamflix", dt.date(2026, 11, 5), "17.99", "Entertainment"))
    [r] = find_recurring(txns, as_of=dt.date(2026, 11, 20))
    assert (r.cadence, r.status, r.charges) == ("monthly", "active", 11)
    assert r.typical_amount == Decimal("15.49")
    assert r.yearly_cost == Decimal("185.88")
    assert r.next_expected == dt.date(2026, 12, 5)
    assert "price increase" in r.flags
    assert r.category == "Entertainment"


def test_missed_charge_and_six_month_insurance():
    gym = monthly("Iron Gym", "40", dt.date(2026, 1, 3), 6)  # last charge June
    insurance = [
        charge("Example Auto Insurance", dt.date(2025, 12, 1), "620"),
        charge("Example Auto Insurance", dt.date(2026, 6, 1), "640"),
    ]
    found = {r.payee: r for r in find_recurring(gym + insurance, as_of=dt.date(2026, 11, 30))}
    assert found["Iron Gym"].status == "missed"
    assert found["Example Auto Insurance"].cadence == "every 6 months"
    assert found["Example Auto Insurance"].status == "active"
    assert found["Example Auto Insurance"].yearly_cost == Decimal("1260.00")


def test_two_subscriptions_from_one_payee_and_trial():
    txns = [charge("App Store", dt.date(2026, 8, 20), "0.99")]
    txns += monthly("App Store", "2.99", dt.date(2026, 9, 1), 3)
    txns += monthly("App Store", "9.99", dt.date(2026, 6, 15), 6)
    found = sorted(find_recurring(txns, as_of=dt.date(2026, 11, 30)), key=lambda r: r.typical_amount)
    assert [r.typical_amount for r in found] == [Decimal("2.99"), Decimal("9.99")]
    assert set(found[0].flags) >= {"new", "free trial converted"}


def test_irregular_and_one_off_charges_are_not_subscriptions():
    txns = [
        charge("Hardware Store", dt.date(2026, m, d), a)
        for m, d, a in [(1, 3, "40"), (1, 29, "35"), (4, 2, "44"), (4, 9, "38"), (9, 1, "41")]
    ]
    txns.append(charge("Concert Tickets", dt.date(2026, 5, 1), "120"))
    transfer = monthly("Online Transfer", "500", dt.date(2026, 1, 1), 6, "Transfer")
    assert find_recurring(txns + transfer) == []


def test_tab_keeps_your_decisions():
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    stream = monthly("Streamflix", "15.49", dt.date(2026, 1, 5), 6)
    gym = monthly("Iron Gym", "40", dt.date(2026, 1, 3), 6)
    book.write_subscriptions(find_recurring(stream + gym))
    rows = {r.get("payee"): r for r in store.read(schema.SUBSCRIPTIONS)}
    store.update(schema.SUBSCRIPTIONS, [(rows["Iron Gym"].row, {"decision": "cancel", "notes": "never go"})])

    book.write_subscriptions(find_recurring(stream))  # the gym charges are gone from the data
    rows = {r.get("payee"): r for r in store.read(schema.SUBSCRIPTIONS)}
    assert rows["Iron Gym"].get("status") == "no longer seen"
    assert rows["Iron Gym"].get("decision") == "cancel"

    book.write_subscriptions(find_recurring(stream + gym))
    rows = {r.get("payee"): r for r in store.read(schema.SUBSCRIPTIONS)}
    assert (rows["Iron Gym"].get("decision"), rows["Iron Gym"].get("notes")) == ("cancel", "never go")
    assert len(rows) == 2
