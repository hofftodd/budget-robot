"""Matching bills to their payments and pay stubs to their deposits in Transactions.

Runs after every poll that imported something, so a bill dropped in before the bank data is matched once the
payment arrives. A match needs the exact amount, a date in the bill's or pay stub's window, and a transaction no
other bill or pay stub has claimed. When several transactions fit, one whose payee shares a word with the provider
or employer wins; with no shared word, only a single candidate is taken.

A matched transaction that has no category yet gets the bill's category (or Income / Paycheck), and when the payee
also names the provider, an exact rule for that payee, so later payments are categorized without the bill.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from budget_robot import schema
from budget_robot.categorize import STATUS_AUTO, STATUS_REVIEWED, to_decimal
from budget_robot.documents import BILL_PAID, BILL_UNPAID, STUB_DEPOSITED, STUB_WAITING
from budget_robot.payroll import PAYROLL_ACCOUNT
from budget_robot.sheet import Book, Record, parse_sheet_date

_GENERIC = {
    "the", "and", "inc", "llc", "co", "corp", "company", "of", "services", "service", "payment", "online", "bill",
    "autopay", "pay", "payroll", "direct", "deposit", "dep", "ach", "web", "ppd", "us", "usa", "america", "american",
}  # fmt: skip


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in _GENERIC}


@dataclass
class _Txn:
    rec: Record
    date: dt.date
    amount: Decimal


@dataclass
class MatchResult:
    bills: int = 0
    paystubs: int = 0
    categorized: int = 0


def _rule_id(kind: str, payee: str) -> str:
    return f"{kind}-" + hashlib.sha1(" ".join(payee.upper().split()).encode()).hexdigest()[:8]


def _pick(cands: list[_Txn], name: str, target: dt.date) -> tuple[_Txn | None, bool]:
    """The best candidate and whether its payee names the provider or employer."""
    want = words(name)
    named = [c for c in cands if want & (words(c.rec.get("payee")) | words(c.rec.get("payee_raw")))]
    pool = named or (cands if len(cands) == 1 else [])
    if not pool:
        return None, False
    return min(pool, key=lambda c: abs((c.date - target).days)), bool(named)


def match_documents(book: Book) -> MatchResult:
    result = MatchResult()
    store = book.store
    bills = store.read(schema.BILLS)
    stubs = store.read(schema.PAYSTUBS)
    open_bills = [r for r in bills if not r.get("transaction_id") and r.get("status") == BILL_UNPAID]
    open_stubs = [r for r in stubs if not r.get("transaction_id") and r.get("status") == STUB_WAITING]
    if not open_bills and not open_stubs:
        return result

    claimed = {r.get("transaction_id") for r in bills + stubs if r.get("transaction_id")}
    txns: list[_Txn] = []
    for r in book.transactions():
        date, amount = parse_sheet_date(r.get("date")), to_decimal(r.get("amount"))
        if date is None or amount is None or r.get("transfer_id") or not r.get("id") or r.get("id") in claimed:
            continue
        if r.get("account") == PAYROLL_ACCOUNT:
            continue  # made from pay stubs; never a bill's payment or a stub's deposit
        txns.append(_Txn(r, date, amount))

    bill_updates: list[tuple[int, dict[str, Any]]] = []
    stub_updates: list[tuple[int, dict[str, Any]]] = []
    txn_updates: list[tuple[int, dict[str, Any]]] = []
    taken: set[str] = set()

    def claim(t: _Txn, category: str, subcategory: str, kind: str, named: bool) -> None:
        taken.add(t.rec.get("id"))
        if not category or t.rec.get("category").strip() or t.rec.get("status") == STATUS_REVIEWED:
            return
        confidence = "bill" if kind == "bill" else "pay stub"
        txn_updates.append(
            (
                t.rec.row,
                {"category": category, "subcategory": subcategory, "status": STATUS_AUTO, "confidence": confidence},
            )
        )
        result.categorized += 1
        payee = t.rec.get("payee").strip()
        if named and payee:
            book.add_rule(
                id=_rule_id(kind, payee),
                pattern=payee,
                match_type="exact",
                category=category,
                subcategory=subcategory,
                created_by=confidence,
                notes=f"From a matched {confidence}",
            )

    for r in open_bills:
        amount = to_decimal(r.get("amount_due"))
        bill_date, due = parse_sheet_date(r.get("bill_date")), parse_sheet_date(r.get("due_date"))
        if amount is None or amount <= 0:
            continue
        if bill_date is not None:
            issued = bill_date
            due = due or issued + dt.timedelta(days=30)
        elif due is not None:
            issued = due - dt.timedelta(days=30)
        else:
            continue
        start, end = issued - dt.timedelta(days=5), due + dt.timedelta(days=20)
        cands = [t for t in txns if t.amount == -amount and start <= t.date <= end and t.rec.get("id") not in taken]
        best, named = _pick(cands, r.get("provider"), due)
        if best is None:
            continue
        bill_updates.append((r.row, {"status": BILL_PAID, "paid_on": best.date, "transaction_id": best.rec.get("id")}))
        result.bills += 1
        claim(best, r.get("category").strip() if named else "", r.get("subcategory").strip(), "bill", named)

    for r in open_stubs:
        net, pay_date = to_decimal(r.get("net")), parse_sheet_date(r.get("pay_date"))
        if net is None or pay_date is None:
            continue
        lo, hi = pay_date - dt.timedelta(days=3), pay_date + dt.timedelta(days=5)
        cands = [t for t in txns if t.amount == net and lo <= t.date <= hi and t.rec.get("id") not in taken]
        best, named = _pick(cands, r.get("employer"), pay_date)
        if best is None:
            continue
        stub_updates.append(
            (r.row, {"status": STUB_DEPOSITED, "deposited_on": best.date, "transaction_id": best.rec.get("id")})
        )
        result.paystubs += 1
        claim(best, "Income", "Paycheck", "pay stub", named)

    store.update(schema.BILLS, bill_updates)
    store.update(schema.PAYSTUBS, stub_updates)
    store.update(schema.TRANSACTIONS, txn_updates)
    return result
