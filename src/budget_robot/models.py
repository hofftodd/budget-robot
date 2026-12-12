"""Plain data types shared by the parsers, the pipeline and the Sheet."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal


def mask_account(number: str) -> str:
    """Keep only the last 4 characters of an account number, so full numbers never reach the Sheet or logs."""
    digits = "".join(ch for ch in number if ch.isalnum())
    return digits[-4:] if digits else ""


_LONG_NUMBER = re.compile(r"\d{7,}")


def mask_numbers(text: str) -> str:
    """Mask any run of 7 or more digits (account and card numbers in a bank's payee or memo text) to its last 4."""
    return _LONG_NUMBER.sub(lambda m: "••" + m.group()[-4:], text)


@dataclass
class Account:
    institution: str = ""
    last4: str = ""
    type: str = ""  # checking, savings, credit card, ...
    name: str = ""  # a name given in the Accounts tab or a profile wins over the generated one

    @property
    def key(self) -> str:
        """Stable identity used for duplicate checks; renaming the account in the Sheet doesn't change it."""
        return "|".join((self.institution, self.type, self.last4))

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        parts = [p for p in (self.institution, self.type) if p]
        base = " ".join(parts) or "Account"
        return f"{base} ••{self.last4}" if self.last4 else base


@dataclass
class Transaction:
    date: dt.date
    amount: Decimal  # negative = money out
    payee_raw: str
    account: str  # Account.label, or the name set in the Accounts tab
    account_key: str = ""  # Account.key
    memo: str = ""
    fitid: str = ""  # the bank's own transaction id (OFX), when there is one
    txn_type: str = ""
    # filled in by the pipeline
    id: str = ""
    payee: str = ""
    category: str = ""
    subcategory: str = ""
    status: str = ""
    confidence: str = ""
    rule_id: str = ""
    transfer_id: str = ""
    source_file: str = ""
    notes: str = ""

    @property
    def month(self) -> str:
        return self.date.strftime("%Y-%m")


@dataclass
class Holding:
    """One position in an investment account on one date. Cash is a holding too (symbol "Cash")."""

    symbol: str  # ticker, or the security's id (CUSIP) when there's no ticker, or "Cash"
    name: str
    value: Decimal
    quantity: Decimal | None = None
    price: Decimal | None = None
    cost_basis: Decimal | None = None
    security_type: str = ""  # Stock, Fund, Bond, Option, Cash, Other


# How each kind of investment activity counts. Money you move in or out, what the account earns, what it costs, and
# trades inside the account (which aren't money in or out at all).
FLOW_CONTRIBUTION = "contribution"
FLOW_WITHDRAWAL = "withdrawal"
FLOW_INCOME = "income"
FLOW_FEE = "fee"
FLOW_TRADE = "trade"
FLOW_OTHER = "other"
FLOWS = [FLOW_CONTRIBUTION, FLOW_WITHDRAWAL, FLOW_INCOME, FLOW_FEE, FLOW_TRADE, FLOW_OTHER]


@dataclass
class Activity:
    """One investment transaction: a buy, sell, dividend, contribution, fee and so on."""

    date: dt.date
    action: str  # buy, sell, dividend, interest, reinvest, contribution, withdrawal, fee, transfer, ...
    flow: str  # one of FLOWS
    amount: Decimal  # the cash effect on the account: + in (sale, dividend, contribution), - out (buy, fee)
    symbol: str = ""
    security: str = ""
    quantity: Decimal | None = None
    price: Decimal | None = None
    description: str = ""
    fitid: str = ""
    account: str = ""
    account_key: str = ""
    id: str = ""


@dataclass
class Statement:
    """What one parser returns for one account in one file."""

    account: Account
    transactions: list[Transaction] = field(default_factory=list)
    balance: Decimal | None = None
    balance_date: dt.date | None = None
    start: dt.date | None = None
    end: dt.date | None = None
    notes: list[str] = field(default_factory=list)
    from_pdf: bool = False  # read by the LLM: matched against other sources by date and amount (see pipeline)
    # Investment accounts: positions on holdings_date (cash included), and buys, sells, dividends and so on.
    holdings: list[Holding] = field(default_factory=list)
    holdings_date: dt.date | None = None
    activity: list[Activity] = field(default_factory=list)
    # A balance from before the period (an investment statement's beginning value), recorded as history only.
    opening_balance: Decimal | None = None
    opening_date: dt.date | None = None
    match_by_last4: bool = False  # the export doesn't name the firm: reuse an account in the Sheet with these last 4


def assign_ids(transactions: list[Transaction]) -> None:
    """Give every transaction a stable id used to skip duplicates.

    The bank's FITID is used when there is one. Otherwise the id hashes account, date, amount and payee, plus a
    counter for identical rows in the same file (two equal coffees on one day stay two rows, and re-importing
    the same file, or an overlapping one, still produces the same ids).
    """
    seen: dict[str, int] = {}
    for t in transactions:
        if t.fitid:
            key = f"fitid|{t.account_key or t.account}|{t.fitid}"
            prefix = "f"
        else:
            payee = " ".join(t.payee_raw.upper().split())
            base = f"{t.account_key or t.account}|{t.date.isoformat()}|{t.amount}|{payee}"
            n = seen.get(base, 0)
            seen[base] = n + 1
            key = f"{base}|{n}"
            prefix = "h"
        t.id = prefix + hashlib.sha256(key.encode()).hexdigest()[:15]


def assign_activity_ids(items: list[Activity]) -> None:
    """Stable ids for investment activity, like `assign_ids`: the firm's own id when there is one, else a hash."""
    seen: dict[str, int] = {}
    for a in items:
        if a.fitid:
            key = f"fitid|{a.account_key}|{a.fitid}"
            prefix = "i"
        else:
            base = f"{a.account_key}|{a.date.isoformat()}|{a.action}|{a.symbol}|{a.amount}|{a.quantity}"
            n = seen.get(base, 0)
            seen[base] = n + 1
            key = f"{base}|{n}"
            prefix = "j"
        a.id = prefix + hashlib.sha256(key.encode()).hexdigest()[:15]
