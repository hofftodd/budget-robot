"""Find charges that repeat on a schedule: subscriptions, memberships and recurring bills.

No model is needed. Charges to the same payee are grouped, split into groups of similar amounts (so one payee can
carry two subscriptions), and a group counts as recurring when the gaps between charges are steady. The result
feeds the Subscriptions tab, which is rebuilt after every import.
"""

from __future__ import annotations

import datetime as dt
import itertools
import statistics
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from budget_robot.models import Transaction
from budget_robot.transfers import TRANSFER_CATEGORY


@dataclass(frozen=True)
class Cadence:
    name: str
    low: int  # accepted gap between charges, in days
    high: int
    per_year: Decimal
    months: int  # 0 for cadences counted in days
    days: int
    min_charges: int
    grace_days: int  # how late a charge can be before it's flagged as missed


CADENCES = [
    Cadence("weekly", 6, 8, Decimal(52), 0, 7, 4, 5),
    Cadence("every 2 weeks", 13, 15, Decimal(26), 0, 14, 3, 7),
    Cadence("monthly", 26, 35, Decimal(12), 1, 0, 3, 12),
    Cadence("every 2 months", 55, 66, Decimal(6), 2, 0, 2, 20),
    Cadence("quarterly", 84, 98, Decimal(4), 3, 0, 2, 25),
    Cadence("every 6 months", 170, 195, Decimal(2), 6, 0, 2, 35),
    Cadence("yearly", 350, 380, Decimal(1), 12, 0, 2, 45),
]

AMOUNT_TOLERANCE = Decimal("0.25")  # charges within 25% of each other belong together (allows price increases)
STEADY_SHARE = 0.75  # share of gaps that must fit the cadence
NEW_DAYS = 90
PRICE_INCREASE = Decimal("1.05")
TRIAL_MAX = Decimal("1.00")
TRIAL_WINDOW_DAYS = 45


@dataclass
class Recurring:
    payee: str
    cadence: str
    typical_amount: Decimal  # positive: what you pay
    latest_amount: Decimal
    yearly_cost: Decimal
    charges: int
    first_charge: dt.date
    last_charge: dt.date
    next_expected: dt.date
    status: str  # active or missed
    flags: list[str] = field(default_factory=list)
    category: str = ""

    @property
    def key(self) -> str:
        """Matches your decision and notes to the same row when the tab is rebuilt."""
        return f"{self.payee.upper()}|{self.cadence}|{self.typical_amount.quantize(Decimal(1))}"


def _add_months(day: dt.date, months: int) -> dt.date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    for d in (day.day, 30, 29, 28):
        try:
            return dt.date(year, month, d)
        except ValueError:
            continue
    raise ValueError(day)


def _clusters(txns: list[Transaction]) -> list[list[Transaction]]:
    """Split one payee's charges into groups of similar size."""
    groups: list[list[Transaction]] = []
    for t in sorted(txns, key=lambda t: abs(t.amount)):
        size = abs(t.amount)
        for g in groups:
            ref = Decimal(str(statistics.median([abs(x.amount) for x in g])))
            if ref and abs(size - ref) / ref <= AMOUNT_TOLERANCE:
                g.append(t)
                break
        else:
            groups.append([t])
    return [sorted(g, key=lambda t: t.date) for g in groups]


def _cadence(dates: list[dt.date]) -> Cadence | None:
    gaps = [(b - a).days for a, b in itertools.pairwise(dates) if (b - a).days > 0]
    if not gaps:
        return None
    for c in CADENCES:
        fits = sum(c.low <= g <= c.high for g in gaps)
        if len(dates) >= c.min_charges and fits / len(gaps) >= STEADY_SHARE:
            return c
    return None


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def find_recurring(transactions: list[Transaction], as_of: dt.date | None = None) -> list[Recurring]:
    """Recurring money-out charges, active ones first, then by yearly cost.

    as_of is the date the data runs to (by default the latest transaction), so a backfill of old statements isn't
    flagged as missed just because today is later.
    """
    spending = [t for t in transactions if t.amount < 0 and t.category != TRANSFER_CATEGORY and t.payee.strip()]
    if not spending:
        return []
    as_of = as_of or max(t.date for t in transactions)
    by_payee: dict[str, list[Transaction]] = {}
    for t in spending:
        by_payee.setdefault(" ".join(t.payee.upper().split()), []).append(t)

    found: list[Recurring] = []
    for payee_txns in by_payee.values():
        tiny = [t for t in payee_txns if abs(t.amount) <= TRIAL_MAX]
        for group in _clusters([t for t in payee_txns if abs(t.amount) > TRIAL_MAX]):
            dates = [t.date for t in group]
            cadence = _cadence(dates)
            if cadence is None:
                continue
            sizes = [abs(t.amount) for t in group]
            typical = _money(Decimal(str(statistics.median(sizes))))
            latest = _money(sizes[-1])
            last = dates[-1]
            if cadence.months:
                next_expected = _add_months(last, cadence.months)
            else:
                next_expected = last + dt.timedelta(days=cadence.days)
            missed = as_of > next_expected + dt.timedelta(days=cadence.grace_days)
            flags = []
            if (as_of - dates[0]).days <= NEW_DAYS:
                flags.append("new")
            if len(sizes) >= 2 and sizes[-1] >= sizes[-2] * PRICE_INCREASE:
                flags.append("price increase")
            if missed:
                flags.append("missed")
            if any(0 <= (dates[0] - t.date).days <= TRIAL_WINDOW_DAYS for t in tiny):
                flags.append("free trial converted")
            categories = [t.category for t in group if t.category]
            found.append(
                Recurring(
                    payee=group[-1].payee,
                    cadence=cadence.name,
                    typical_amount=typical,
                    latest_amount=latest,
                    yearly_cost=_money(typical * cadence.per_year),
                    charges=len(group),
                    first_charge=dates[0],
                    last_charge=last,
                    next_expected=next_expected,
                    status="missed" if missed else "active",
                    flags=flags,
                    category=max(set(categories), key=categories.count) if categories else "",
                )
            )
    found.sort(key=lambda r: (r.status != "active", -r.yearly_cost, r.payee))
    return found
