"""Insurance taken out of your pay, as spending.

Only net pay reaches the bank, so premiums deducted from a paycheck (medical, dental, vision, life, disability, ...)
never show up in Transactions. This turns each pay stub's insurance deductions into transactions in a pretend
account, "Pay stub deductions", plus one Income / Paycheck row per stub for the same total. Spending then counts
the premiums, income counts the pay that covered them, and the account itself always nets to zero.

Taxes, retirement and HSA/FSA contributions are left out: they aren't spending. Which lines count comes from the
Rules tab first (rules whose account is "Pay stub deductions", matched against the line's name as the pay stub
shows it, e.g. "Dental Pretax"), then from the common names below. A rule can add a line the defaults miss, or
send one to a category of another kind to leave it out.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from budget_robot.categorize import STATUS_AUTO, Rule
from budget_robot.models import Transaction
from budget_robot.sheet import Record, parse_sheet_date

PAYROLL_ACCOUNT = "Pay stub deductions"
CONFIDENCE = "pay stub"
DEFAULT_RULE_ID = "paystub-default"

HEALTH = ("Health", "Health insurance")
LIFE = ("Insurance", "Life & disability")
OTHER = ("Insurance", "Umbrella & other")

# Never spending, whatever else the name says ("Life" in a 401(k) plan's name, "Health" in an HSA's).
_NEVER = re.compile(r"\b(hsa|fsa|health sav\w*|401|403|457|roth|ira|retire\w*|pension|espp|tax\w*)\b|401\(k\)", re.I)
# First match wins, so "accidental death" is life cover and not the accident plan below it.
_DEFAULTS: list[tuple[re.Pattern[str], tuple[str, str]]] = [
    (re.compile(r"\bad\s*&\s*d\b|accidental death|\blife\b", re.I), LIFE),
    (re.compile(r"disab\w*|\bstd\b|\bltd\b", re.I), LIFE),
    (re.compile(r"medical|health\s*(ins\w*|plan)|\b(med|hdhp|ppo|hmo|epo)\b|dental|vision", re.I), HEALTH),
    (re.compile(r"id(entity)?\s*theft|identity|legal|accident|critical|hospital|cancer|pet\s*ins|long.term care", re.I),
     OTHER),
]  # fmt: skip

_LINE = re.compile(r"^(?P<name>.*?\S)\s+(?P<sign>\+?)(?P<amount>-?[\d,]*\d(?:\.\d+)?)$")


def parse_details(details: str) -> list[tuple[str, Decimal]]:
    """The Paystubs tab's details ("Dental Pretax 15.49; Roth 1,265.55; Bonus +100.00") as (name, amount) pairs.

    Additions (a "+" before the amount) are pay, not deductions, so they're left out.
    """
    out = []
    for part in details.split(";"):
        m = _LINE.match(part.strip())
        if not m or m["sign"]:
            continue
        try:
            amount = Decimal(m["amount"].replace(",", ""))
        except InvalidOperation:
            continue
        out.append((m["name"], amount))
    return out


@dataclass
class Line:
    name: str
    amount: Decimal
    category: str
    subcategory: str
    rule_id: str


def _probe(name: str, amount: Decimal) -> Transaction:
    return Transaction(
        date=dt.date.min, amount=-amount, payee_raw=name, payee=name, account=PAYROLL_ACCOUNT, status=STATUS_AUTO
    )


def classify(
    name: str, amount: Decimal, rules: list[Rule], kinds: dict[tuple[str, str], str]
) -> tuple[str, str, str] | None:
    """(category, subcategory, rule id) when this deduction is spending, else None."""
    ordered = sorted(
        (r for r in rules if r.account.strip().lower() == PAYROLL_ACCOUNT.lower()), key=lambda r: r.specificity
    )
    probe = _probe(name, amount)
    rule = next((r for r in ordered if r.matches(probe)), None)
    if rule is not None:
        found = (rule.category, rule.subcategory, rule.id)
    elif _NEVER.search(name):
        return None
    else:
        hit = next((cat for pattern, cat in _DEFAULTS if pattern.search(name)), None)
        if hit is None:
            return None
        found = (hit[0], hit[1], DEFAULT_RULE_ID)
    kind = kinds.get((found[0], found[1])) or kinds.get((found[0], ""))
    return found if kind == "expense" else None


def insurance_lines(details: str, rules: list[Rule], kinds: dict[tuple[str, str], str]) -> list[Line]:
    out = []
    for name, amount in parse_details(details):
        if amount <= 0:
            continue
        found = classify(name, amount, rules, kinds)
        if found is not None:
            out.append(Line(name, amount, *found))
    return out


def _id(*parts: object) -> str:
    return "d" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:15]


def withheld_id(stub_key: str) -> str:
    return _id(stub_key, "withheld")


@dataclass
class Plan:
    new: list[Transaction]
    withheld_updates: list[tuple[str, Decimal]]  # (transaction id, new amount) for stubs whose total changed


def plan(
    stubs: list[Record],
    rules: list[Rule],
    categories: list[tuple[str, str, str]],
    existing: dict[str, Decimal | None],
) -> Plan:
    """Transactions to add for every pay stub's insurance deductions, given the ids (and amounts) already in the
    Sheet. Safe to run again: a line already there isn't added twice, and when a new rule makes another line count,
    that line is added and the stub's Income row is corrected to the new total."""
    kinds = {(c, s): k for c, s, k in categories}
    result = Plan([], [])
    for r in stubs:
        pay_date = parse_sheet_date(r.get("pay_date"))
        if pay_date is None:
            continue
        employer = r.get("employer").strip()
        key = r.get("key").strip() or _id(employer.upper(), pay_date, r.get("net"))
        lines = insurance_lines(r.get("details"), rules, kinds)
        if not lines:
            continue
        memo = f"Deducted from the {pay_date:%Y-%m-%d} pay stub" + (f" ({employer})" if employer else "")
        for ln in lines:
            tid = _id(key, ln.name, ln.amount)
            if tid in existing:
                continue
            result.new.append(
                Transaction(
                    date=pay_date,
                    amount=-ln.amount,
                    payee_raw=ln.name,
                    payee=ln.name,
                    account=PAYROLL_ACCOUNT,
                    memo=memo,
                    id=tid,
                    category=ln.category,
                    subcategory=ln.subcategory,
                    status=STATUS_AUTO,
                    confidence=CONFIDENCE,
                    rule_id=ln.rule_id,
                    source_file=r.get("source_file"),
                )
            )
        total = sum((ln.amount for ln in lines), Decimal(0))
        wid = withheld_id(key)
        if wid not in existing:
            result.new.append(
                Transaction(
                    date=pay_date,
                    amount=total,
                    payee_raw="Insurance withheld from pay",
                    payee=employer or "Paycheck",
                    account=PAYROLL_ACCOUNT,
                    memo=memo,
                    id=wid,
                    category="Income",
                    subcategory="Paycheck",
                    status=STATUS_AUTO,
                    confidence=CONFIDENCE,
                    rule_id=DEFAULT_RULE_ID,
                    source_file=r.get("source_file"),
                    notes="The pay that covered this stub's insurance deductions, which never reach the bank",
                )
            )
        elif existing[wid] != total:
            result.withheld_updates.append((wid, total))
    return result
