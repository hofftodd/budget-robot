"""Payee clean-up and rule-based categorizing.

Rules live in the Rules tab, so you can read and edit them. Phase 2 adds the model for transactions no rule covers
and learns new rules from your corrections; for now an uncovered transaction is marked "needs review".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from budget_robot.models import Transaction

STATUS_AUTO = "auto"
STATUS_REVIEW = "needs review"
STATUS_REVIEWED = "reviewed"

_PREFIXES = [
    r"POS (PURCHASE|DEBIT|WITHDRAWAL)",
    r"DEBIT CARD (PURCHASE|PURCH)( -)?",
    r"PURCHASE AUTHORIZED ON \d\d/\d\d",
    r"PURCHASE( RETURN)?",
    r"CHECKCARD \d{4}",
    r"CHECK CARD PURCHASE",
    r"VISA (DDA )?PUR(CHASE)?",
    r"RECURRING (PAYMENT|DEBIT)( AUTHORIZED ON \d\d/\d\d)?",
    r"PREAUTHORIZED (DEBIT|CREDIT)",
    r"ACH (DEBIT|CREDIT|WITHDRAWAL|DEPOSIT)",
    r"ELECTRONIC (WITHDRAWAL|DEPOSIT)",
    r"EXTERNAL (WITHDRAWAL|DEPOSIT)",
    r"SQ ?\*",
    r"TST ?\*",
    r"SP ?\*",
]
_PREFIX_RE = re.compile(r"^(?:" + "|".join(_PREFIXES) + r")\s*", re.IGNORECASE)
_NOISE = [
    re.compile(r"\bX{2,}\d{2,}\b", re.I),  # masked card numbers
    re.compile(r"\bCARD \d{4}\b", re.I),
    re.compile(r"\b\d{1,2}/\d{1,2}(/\d{2,4})?\b"),  # dates
    re.compile(r"#\s*\d+"),  # store numbers
    re.compile(r"\b[A-Z]*\d{5,}[A-Z0-9]*\b", re.I),  # reference numbers
    re.compile(r"\s+\*+\s*"),
]


def clean_payee(raw: str) -> str:
    """Turn a bank's payee text into a stable merchant name.

    For example "POS PURCHASE STARBUCKS #1234 12/03" becomes "Starbucks".
    """
    text = " ".join(raw.split())
    for _ in range(2):  # some banks stack two prefixes
        text = _PREFIX_RE.sub("", text)
    for pat in _NOISE:
        text = pat.sub(" ", text)
    text = " ".join(text.split()).strip(" -*.,")
    if not text:
        return " ".join(raw.split())
    return text.title() if text.isupper() or text.islower() else text


MATCH_ORDER = {"exact": 0, "starts with": 1, "contains": 2, "regex": 3}


@dataclass
class Rule:
    id: str
    pattern: str
    match_type: str = "contains"
    category: str = ""
    subcategory: str = ""
    min_amount: Decimal | None = None  # compared with the amount's size, so 50..100 means "between $50 and $100"
    max_amount: Decimal | None = None
    account: str = ""
    created_by: str = "you"

    def __post_init__(self) -> None:
        self.match_type = (self.match_type or "contains").strip().lower()
        if self.match_type not in MATCH_ORDER:
            self.match_type = "contains"
        self._regex = None
        if self.match_type == "regex":
            try:
                self._regex = re.compile(self.pattern, re.IGNORECASE)
            except re.error:
                self._regex = None

    def matches(self, txn: Transaction) -> bool:
        if not self.pattern or not self.category:
            return False
        if self.account and self.account.strip().lower() != txn.account.lower():
            return False
        size = abs(txn.amount)
        if self.min_amount is not None and size < self.min_amount:
            return False
        if self.max_amount is not None and size > self.max_amount:
            return False
        pattern = self.pattern.strip().upper()
        for text in (txn.payee.upper(), " ".join(txn.payee_raw.upper().split())):
            if self.match_type == "exact" and text == pattern:
                return True
            if self.match_type == "starts with" and text.startswith(pattern):
                return True
            if self.match_type == "contains" and pattern in text:
                return True
            if self.match_type == "regex" and self._regex is not None and self._regex.search(text):
                return True
        return False

    @property
    def specificity(self) -> tuple[int, int, int]:
        has_limits = int(self.min_amount is not None or self.max_amount is not None or bool(self.account))
        return (MATCH_ORDER[self.match_type], -has_limits, -len(self.pattern))


def to_decimal(value: object) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None


def categorize(transactions: list[Transaction], rules: list[Rule]) -> None:
    ordered = sorted(rules, key=lambda r: r.specificity)
    for t in transactions:
        if not t.payee:
            t.payee = clean_payee(t.payee_raw)
        rule = next((r for r in ordered if r.matches(t)), None)
        if rule is not None:
            t.category, t.subcategory = rule.category, rule.subcategory
            t.status, t.confidence, t.rule_id = STATUS_AUTO, "rule", rule.id
        else:
            t.status = STATUS_REVIEW
