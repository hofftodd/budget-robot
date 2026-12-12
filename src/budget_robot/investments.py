"""Investments and net worth: asset classes, net worth by month, and tying contributions to bank transfers.

Nothing here talks to the Sheet; `sheet.Book` reads the tabs and passes plain values in.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from budget_robot import schema
from budget_robot.models import FLOW_CONTRIBUTION, FLOW_WITHDRAWAL, Holding

# ------------------------------------------------------------------------------------------------ asset classes

CASH_CLASS = "Cash"
_CLASS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (CASH_CLASS, re.compile(r"\b(MONEY MARKET|MMF|SWEEP|CASH RESERVES?|CORE POSITION|FDIC)\b")),
    ("Target date", re.compile(r"\b(TARGET|RETIREMENT|LIFECYCLE|FREEDOM)\b.*\b20\d\d\b|\bTARGET DATE\b")),
    (
        "Bonds",
        re.compile(r"\b(BOND|BD|TREASURY|TREAS|T-BILL|FIXED INCOME|INCOME FUND|MUNICIPAL|MUNI|TIPS|AGGREGATE)\b"),
    ),
    (
        "International stocks",
        re.compile(r"\b(INTL|INTERNATIONAL|EMERGING|DEVELOPED|EX[- ]US|WORLD EX|EUROPE|PACIFIC|FOREIGN|GLOBAL EX)\b"),
    ),
    ("Real estate", re.compile(r"\b(REIT|REAL ESTATE)\b")),
]
_TYPE_CLASSES = {"Cash": CASH_CLASS, "Bond": "Bonds", "Stock": "US stocks", "Fund": "US stocks", "Option": "Other"}


def guess_asset_class(h: Holding) -> str:
    """A first guess from the security's type and name. You can change it in the Holdings tab; it's kept."""
    if h.security_type == "Cash" or h.symbol.upper() == "CASH":
        return CASH_CLASS
    name = h.name.upper()
    for cls, pattern in _CLASS_PATTERNS:
        if pattern.search(name):
            return cls
    return _TYPE_CLASSES.get(h.security_type, "Other")


# ------------------------------------------------------------------------------------------------ net worth

GROUP_CASH = "cash"
GROUP_INVESTMENTS = "investments"
GROUP_RETIREMENT = "retirement"
GROUP_PROPERTY = "property"
GROUP_DEBTS = "debts"


def group_of(account_type: str, has_holdings: bool = False) -> str:
    t = account_type.strip().lower()
    if t in {x.lower() for x in schema.DEBT_TYPES}:
        return GROUP_DEBTS
    if t in {x.lower() for x in schema.RETIREMENT_TYPES}:
        return GROUP_RETIREMENT
    if t in {x.lower() for x in schema.PROPERTY_TYPES}:
        return GROUP_PROPERTY
    if t in {x.lower() for x in schema.INVESTMENT_TYPES} or has_holdings:
        return GROUP_INVESTMENTS
    return GROUP_CASH


@dataclass
class AccountHistory:
    """What's known about one account: its group, the balances statements showed, and its transactions."""

    name: str
    group: str
    snapshots: list[tuple[dt.date, Decimal]] = field(default_factory=list)
    transactions: list[tuple[dt.date, Decimal]] = field(default_factory=list)

    def signed(self, balance: Decimal) -> Decimal:
        # Banks show what you owe on a card or loan as either sign; a debt always lowers net worth.
        return -abs(balance) if self.group == GROUP_DEBTS else balance

    def balance_on(self, day: dt.date) -> tuple[Decimal | None, bool]:
        """The balance at the end of a day, and whether it was worked out backwards from a later statement.

        From the newest statement on or before the day, plus the transactions since (for accounts with
        transactions; an investment account's value moves with the market, so it's carried as it was). Before
        the first statement, a bank or card balance is worked back from the first statement through its
        transactions, but not past the account's first transaction.
        """
        before = [(d, b) for d, b in self.snapshots if d <= day]
        if before:
            d0, b0 = max(before, key=lambda x: x[0])
            moved = sum((a for d, a in self.transactions if d0 < d <= day), Decimal(0))
            return self.signed(b0) + moved, False
        if (
            not self.transactions
            or not self.snapshots
            or self.group in (GROUP_INVESTMENTS, GROUP_RETIREMENT, GROUP_PROPERTY)
        ):
            return None, False
        if day < min(d for d, _ in self.transactions):
            return None, False
        d1, b1 = min(self.snapshots, key=lambda x: x[0])
        moved = sum((a for d, a in self.transactions if day < d <= d1), Decimal(0))
        return self.signed(b1) - moved, True


@dataclass
class NetWorthRow:
    month: dt.date  # the last day of the month, or the as-of day for the current month
    cash: Decimal
    investments: Decimal
    retirement: Decimal
    debts: Decimal
    estimated: list[str]
    property_value: Decimal = Decimal(0)  # a home, a car: values you type into Accounts
    # Change since the previous month among accounts known in both: an account counted for the first time (a new
    # statement, a home you typed in) isn't a gain. None for the first row.
    change: Decimal | None = None
    new_accounts: list[str] = field(default_factory=list)

    @property
    def net_worth(self) -> Decimal:
        return self.cash + self.investments + self.retirement + self.property_value + self.debts


MAX_MONTHS = 120


def _month_end(day: dt.date) -> dt.date:
    nxt = (day.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    return nxt - dt.timedelta(days=1)


def net_worth_by_month(accounts: Iterable[AccountHistory], today: dt.date) -> list[NetWorthRow]:
    """One row per month from the first statement balance to this month (as of today)."""
    accounts = [a for a in accounts if a.snapshots]
    if not accounts:
        return []
    first = min(d for a in accounts for d, _ in a.snapshots)
    for a in accounts:
        if a.group in (GROUP_CASH, GROUP_DEBTS) and a.transactions:
            first = min(first, min(d for d, _ in a.transactions))
    first = max(first, (today.replace(day=1) - dt.timedelta(days=31 * MAX_MONTHS)).replace(day=1))
    rows: list[NetWorthRow] = []
    values: list[dict[int, Decimal]] = []  # per row: each known account's value, by its position in accounts
    month = first.replace(day=1)
    while month <= today:
        end = min(_month_end(month), today)
        totals: dict[str, Decimal] = defaultdict(Decimal)
        estimated: list[str] = []
        known: dict[int, Decimal] = {}
        for n, a in enumerate(accounts):
            value, guessed = a.balance_on(end)
            if value is None:
                continue
            totals[a.group] += value
            known[n] = value
            if guessed:
                estimated.append(a.name)
        values.append(known)
        rows.append(
            NetWorthRow(
                month=end,
                cash=totals[GROUP_CASH],
                investments=totals[GROUP_INVESTMENTS],
                retirement=totals[GROUP_RETIREMENT],
                property_value=totals[GROUP_PROPERTY],
                debts=totals[GROUP_DEBTS],
                estimated=sorted(estimated),
            )
        )
        month = _month_end(month) + dt.timedelta(days=1)
    # Leading months where nothing was known yet aren't worth a row.
    while rows and not any(
        (rows[0].cash, rows[0].investments, rows[0].retirement, rows[0].property_value, rows[0].debts)
    ):
        rows.pop(0)
        values.pop(0)
    for i in range(1, len(rows)):
        before, now = values[i - 1], values[i]
        rows[i].change = sum((v - before[n] for n, v in now.items() if n in before), Decimal(0)) - sum(
            (v for n, v in before.items() if n not in now), Decimal(0)
        )
        rows[i].new_accounts = sorted(accounts[n].name for n in now if n not in before)
    return rows


# ------------------------------------------------------------------------------------------------ transfers

TRANSFER_DAYS = 4  # a bank transfer and its arrival at the investment firm can post a few days apart


@dataclass
class MoneyMove:
    """A contribution or withdrawal in an investment account, waiting to be tied to its bank transaction."""

    row: int
    id: str
    date: dt.date
    amount: Decimal  # + into the investment account
    account: str
    group: str
    flow: str


@dataclass
class BankRow:
    row: int
    id: str
    date: dt.date
    amount: Decimal
    account: str
    payee: str


def pair_money_moves(moves: list[MoneyMove], bank: list[BankRow]) -> list[tuple[MoneyMove, BankRow]]:
    """Each contribution with the bank transaction that paid it (and each withdrawal with its deposit).

    Equal and opposite amounts, a different account, at most TRANSFER_DAYS apart; closest date first. A bank row
    is used once.
    """
    pairs: list[tuple[MoneyMove, BankRow]] = []
    used: set[int] = set()
    for m in sorted(moves, key=lambda m: m.date):
        if m.flow not in (FLOW_CONTRIBUTION, FLOW_WITHDRAWAL) or m.amount == 0:
            continue
        fits = [
            b
            for b in bank
            if b.row not in used
            and b.amount == -m.amount
            and b.account != m.account
            and abs((b.date - m.date).days) <= TRANSFER_DAYS
        ]
        if not fits:
            continue
        best = min(fits, key=lambda b: (abs((b.date - m.date).days), b.row))
        used.add(best.row)
        pairs.append((m, best))
    return pairs
