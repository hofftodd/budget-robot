"""Tag moves between your own accounts as transfers, so they don't count as spending or income.

Two transactions pair up when they're in different accounts, have equal and opposite amounts, are at most 3 days
apart, and at least one of them reads like a transfer or a card payment. Each pair shares a transfer id.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from budget_robot.categorize import STATUS_AUTO, STATUS_REVIEWED
from budget_robot.models import Transaction

TRANSFER_CATEGORY = "Transfer"
MAX_DAYS = 3
_HINT = re.compile(
    r"TRANSFER|XFER|AUTOPAY|AUTO PAY|PAYMENT|PMT|THANK YOU|ONLINE BANKING|ZELLE TO SELF|SWEEP", re.IGNORECASE
)


@dataclass
class Candidate:
    """A transaction that may be one side of a transfer: one from this import, or one already in the Sheet."""

    txn: Transaction
    row: int | None = None  # Sheet row for one already there; None for a new one
    changed: bool = False


def _looks_like_transfer(t: Transaction) -> bool:
    return bool(_HINT.search(t.payee_raw) or _HINT.search(t.memo))


def _eligible(t: Transaction) -> bool:
    if t.transfer_id:
        return False
    if t.status == STATUS_REVIEWED and t.category and t.category != TRANSFER_CATEGORY:
        return False  # you decided what this is
    return True


def pair_transfers(candidates: list[Candidate]) -> list[Candidate]:
    """Pair transfers in place; return the candidates that changed (new and existing)."""
    pool = [c for c in candidates if _eligible(c.txn) and c.txn.amount != 0]
    pool.sort(key=lambda c: c.txn.date)
    for _i, a in enumerate(pool):
        if a.txn.transfer_id or a.txn.amount >= 0:
            continue  # pair from the money-out side
        best: Candidate | None = None
        best_gap = MAX_DAYS + 1
        for b in pool:
            t = b.txn
            if b is a or t.transfer_id or t.amount != -a.txn.amount:
                continue
            if t.account == a.txn.account:
                continue
            gap = abs((t.date - a.txn.date).days)
            if gap > MAX_DAYS or not (_looks_like_transfer(a.txn) or _looks_like_transfer(t)):
                continue
            if a.row is not None and b.row is not None:
                continue  # both already in the Sheet: leave old data alone
            if gap < best_gap:
                best, best_gap = b, gap
        if best is None:
            continue
        tid = "T" + hashlib.sha256("|".join(sorted((a.txn.id, best.txn.id))).encode()).hexdigest()[:10]
        for c in (a, best):
            c.txn.transfer_id = tid
            c.txn.category, c.txn.subcategory = TRANSFER_CATEGORY, ""
            if c.txn.status != STATUS_REVIEWED:
                c.txn.status, c.txn.confidence = STATUS_AUTO, "transfer"
            c.changed = True
    return [c for c in candidates if c.changed]
