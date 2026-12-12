"""Investment exports as CSV, XLSX or XLS: positions (what you hold) and activity (buys, sells, dividends...).

Brokerages lay these out in their own ways, so, like bank exports, they're recognised by common column names.
A positions table has a symbol and a value and no date column; an activity table has a date, a symbol or a quantity,
an action and an amount. Bank exports never have a symbol or quantity column, so they're not mistaken for these.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import re
from decimal import Decimal
from pathlib import PurePath

from budget_robot.models import (
    FLOW_CONTRIBUTION,
    FLOW_FEE,
    FLOW_INCOME,
    FLOW_OTHER,
    FLOW_TRADE,
    FLOW_WITHDRAWAL,
    Account,
    Activity,
    Holding,
    Statement,
    mask_account,
)

POSITION_ALIASES: dict[str, list[str]] = {
    "symbol": ["symbol", "ticker", "symbol/cusip", "ticker symbol"],
    "name": ["description", "investment name", "security description", "security name", "name", "fund name"],
    "quantity": ["quantity", "shares", "units", "qty", "share balance", "shares held"],
    "price": ["last price", "price", "share price", "current price", "closing price", "price ($)", "nav"],
    "value": [
        "current value",
        "market value",
        "total value",
        "value",
        "market value ($)",
        "current value ($)",
        "mkt val (market value)",
        "balance",
    ],
    "cost_basis": ["cost basis total", "cost basis", "total cost basis", "cost basis ($)", "cost", "total cost"],
    "account": ["account number", "account name", "account", "account #"],
    "account_name": ["account name", "account type", "registration"],
    "type": ["security type", "asset type", "investment type", "security class"],
}
ACTIVITY_ALIASES: dict[str, list[str]] = {
    "date": ["run date", "trade date", "date", "transaction date", "activity date", "process date", "settlement date"],
    # Some exports (Betterment's) say what happened only in a description column next to a security column.
    "action": ["action", "transaction type", "activity", "type", "transaction", "description"],
    "symbol": [*POSITION_ALIASES["symbol"], "security"],
    "security": [
        "description",
        "investment name",
        "security description",
        "security name",
        "investment",
        "transaction description",
        "name",
    ],
    "quantity": ["quantity", "shares", "units", "qty", "shares/units"],
    "price": ["price", "price ($)", "share price", "unit price"],
    "amount": ["amount", "amount ($)", "net amount", "principal amount", "total amount", "net amount ($)"],
    "account": [*POSITION_ALIASES["account"], "plan number"],
    "account_name": ["plan name", "account type", "registration"],
}
# A workplace plan's export (Fidelity NetBenefits and the like) names the plan, not the kind of account.
PLAN_WORDS = {"plan number", "plan name"}
DATE_WORDS = {"date", "run date", "trade date", "transaction date", "settlement date", "activity date", "as of"}
SCAN_ROWS = 25

# Security type words in an export, as Holding.security_type.
SECURITY_TYPES = [
    ("cash", "Cash"),
    ("money market", "Cash"),
    ("mutual fund", "Fund"),
    ("etf", "Fund"),
    ("fund", "Fund"),
    ("bond", "Bond"),
    ("fixed income", "Bond"),
    ("option", "Option"),
    ("equity", "Stock"),
    ("stock", "Stock"),
]

# Activity text -> (action, flow). The first match wins; "+" and "-" pick by the amount's sign.
ACTIONS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"REINVEST"), "reinvest", "reinvest"),
    (re.compile(r"DIVIDEND|\bDIV\b"), "dividend", FLOW_INCOME),
    (re.compile(r"INTEREST"), "interest", FLOW_INCOME),
    (re.compile(r"CAP(ITAL)? ?GAIN|\bCG\b|LT CAP|ST CAP"), "capital gain", FLOW_INCOME),
    (re.compile(r"REALIZED GAIN|GAIN/LOSS"), "realized gain/loss", FLOW_OTHER),  # bookkeeping, not cash
    (re.compile(r"EXCHANGE"), "exchange", FLOW_TRADE),  # one fund for another inside the account
    (re.compile(r"\bFEE|COMMISSION|ADVISORY|MANAGEMENT CHARGE|EXPENSE"), "fee", FLOW_FEE),
    (re.compile(r"BOUGHT|\bBUY|PURCHASE"), "buy", FLOW_TRADE),
    (re.compile(r"\bTRADE"), "trade", FLOW_TRADE),
    (re.compile(r"\bSOLD|\bSELL|REDEMPTION|REDEEM"), "sell", FLOW_TRADE),
    (re.compile(r"CONTRIBUTION|DEPOSIT|FUNDS? (TRANSFER )?RECEIVED|TRANSFER IN"), "contribution", "+"),
    (re.compile(r"WITHDRAWAL|DISTRIBUTION|DISBURSEMENT|TRANSFER OUT"), "withdrawal", "-"),
    (re.compile(r"TRANSFER|JOURNAL|MONEYLINK|ACH|EFT|WIRE"), "transfer", "+-"),
]


def _norm(cell: str) -> str:
    return " ".join(cell.strip().lower().replace("_", " ").split())


def _roles(header: list[str], aliases: dict[str, list[str]]) -> dict[str, int]:
    cells = [_norm(c) for c in header]
    found: dict[str, int] = {}
    used: set[int] = set()
    for role, names in aliases.items():
        for alias in names:
            if alias in cells and cells.index(alias) not in used:
                found[role] = cells.index(alias)
                used.add(cells.index(alias))
                break
    return found


def find_layout(rows: list[list[str]]) -> tuple[str, int, dict[str, int]] | None:
    """("positions" or "activity", header row index, roles), or None for a table that's neither."""
    for i, row in enumerate(rows[:SCAN_ROWS]):
        cells = {_norm(c) for c in row}
        act = _roles(row, ACTIVITY_ALIASES)
        if "date" in act and "amount" in act and "action" in act and ("symbol" in act or "quantity" in act):
            return "activity", i, act
        pos = _roles(row, POSITION_ALIASES)
        if "symbol" in pos and "value" in pos and not cells & DATE_WORDS:
            return "positions", i, pos
    return None


def _cell(row: list[str], idx: int | None) -> str:
    return row[idx] if idx is not None and idx < len(row) else ""


_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "%Y-%m-%d", "{0}-{1}-{2}"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), "%m/%d/%Y", "{0}/{1}/{2}"),
    (re.compile(r"\b([A-Za-z]{3})-(\d{1,2})-(\d{4})\b"), "%b-%d-%Y", "{0}-{1}-{2}"),
    (re.compile(r"\b([A-Za-z]{3,9}) (\d{1,2}),? (\d{4})\b"), "%B %d %Y", "{0} {1} {2}"),
]


def find_dates(text: str) -> list[dt.date]:
    out = []
    for pattern, fmt, joiner in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            raw = joiner.format(*m.groups())
            for f in (fmt, fmt.replace("%B", "%b")):
                try:
                    out.append(dt.datetime.strptime(raw, f).date())
                    break
                except ValueError:
                    continue
    return out


def _as_of(rows: list[list[str]], header_idx: int, data_rows: set[int], name: str, today: dt.date) -> dt.date:
    """The date the positions are from: a date written around the table ("as of", "downloaded"), else one in the
    file name, else today."""
    found: list[dt.date] = []
    for i, row in enumerate(rows):
        if i == header_idx or i in data_rows:
            continue
        found += find_dates(" ".join(row))
    found = [d for d in found if d <= today]
    if found:
        return max(found)
    stem = PurePath(name).stem.replace("_", " ")
    in_name = [d for d in find_dates(stem) if d <= today]
    m = re.search(r"(20\d\d)(\d\d)(\d\d)", stem)
    if not in_name and m:
        with contextlib.suppress(ValueError):
            in_name = [dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))]
    return max(in_name) if in_name else today


# Words in an account's name or registration, as an Accounts type.
ACCOUNT_TYPE_WORDS = [
    (re.compile(r"CASH RESERVE"), "Savings"),
    (re.compile(r"\bROTH\b"), "Roth IRA"),
    (re.compile(r"\bIRA\b|ROLLOVER"), "IRA"),
    (re.compile(r"401\s?\(?K\)?"), "401(k)"),
    (re.compile(r"403\s?\(?B\)?"), "403(b)"),
    (re.compile(r"\bHSA\b|HEALTH SAVINGS"), "HSA"),
    (re.compile(r"\b529\b"), "529"),
]


def account_type(text: str) -> str:
    upper = text.upper()
    for pattern, kind in ACCOUNT_TYPE_WORDS:
        if pattern.search(upper):
            return kind
    return "Investment"


def _account(raw: str, default: str, kind_text: str = "", plan: bool = False) -> tuple[str, Account]:
    raw = raw.strip()
    last4 = mask_account(raw) if raw and any(ch.isdigit() for ch in raw) else ""
    kind = account_type(f"{kind_text} {raw}")
    if plan and kind == "Investment":
        kind = "401(k)"
    name = f"{kind} ••{last4}" if last4 else (raw or default)
    return name, Account(institution="", last4=last4, type=kind, name=name if not last4 else "")


def _security_type(text: str, symbol: str, name: str) -> str:
    t = text.lower()
    for word, kind in SECURITY_TYPES:
        if word in t:
            return kind
    if "MONEY MARKET" in name.upper() or symbol.endswith("**"):
        return "Cash"
    return "Fund" if re.fullmatch(r"[A-Z]{4}X", symbol) else ("Stock" if symbol else "Other")


def parse_positions(
    rows: list[list[str]], header_idx: int, roles: dict[str, int], name: str, today: dt.date
) -> list[Statement]:
    from budget_robot.parsers.tabular import parse_amount

    default = PurePath(name).stem
    by_account: dict[str, Statement] = {}
    data_rows: set[int] = set()
    for i, row in enumerate(rows[header_idx + 1 :], start=header_idx + 1):
        symbol = _cell(row, roles.get("symbol")).strip()
        value = parse_amount(_cell(row, roles.get("value")))
        if not symbol or value is None:
            continue
        low = symbol.lower()
        if low.startswith(("total", "account total", "pending")) or " " in symbol.strip("* "):
            continue  # totals, pending activity and footnotes
        data_rows.add(i)
        acct_name, account = _account(_cell(row, roles.get("account")), default, _cell(row, roles.get("account_name")))
        st = by_account.setdefault(acct_name, Statement(account=account))
        sec_name = _cell(row, roles.get("name")).strip()
        kind = _security_type(_cell(row, roles.get("type")), symbol, sec_name)
        clean = symbol.strip("* ")
        st.holdings.append(
            Holding(
                symbol="Cash" if kind == "Cash" and clean.upper() in ("CASH", "") else clean,
                name=sec_name or clean,
                value=value,
                quantity=parse_amount(_cell(row, roles.get("quantity"))),
                price=parse_amount(_cell(row, roles.get("price"))),
                cost_basis=parse_amount(_cell(row, roles.get("cost_basis"))),
                security_type=kind,
            )
        )
    as_of = _as_of(rows, header_idx, data_rows, name, today)
    for st in by_account.values():
        st.holdings_date = st.balance_date = st.end = as_of
        st.balance = sum((h.value for h in st.holdings), Decimal(0))
        st.match_by_last4 = True
    return list(by_account.values())


def classify(text: str, amount: Decimal) -> tuple[str, str, Decimal]:
    """(action, flow, amount) for an activity row's text. The amount's sign is kept as the export shows it."""
    upper = text.upper()
    for pattern, action, flow in ACTIONS:
        if not pattern.search(upper):
            continue
        if flow == "reinvest":
            # A reinvestment shown as a purchase (negative) sits next to its dividend row: count it as a trade,
            # so the dividend isn't counted twice. Shown as income (positive), it's income.
            return ("reinvest", FLOW_TRADE, amount) if amount < 0 else ("reinvest", FLOW_INCOME, amount)
        if flow == "+":
            return action, (FLOW_CONTRIBUTION if amount >= 0 else FLOW_WITHDRAWAL), amount
        if flow == "-":
            return action, (FLOW_WITHDRAWAL if amount <= 0 else FLOW_CONTRIBUTION), amount
        if flow == "+-":
            return (
                ("contribution", FLOW_CONTRIBUTION, amount) if amount >= 0 else ("withdrawal", FLOW_WITHDRAWAL, amount)
            )
        return action, flow, amount
    return "other", FLOW_OTHER, amount


def parse_activity(rows: list[list[str]], header_idx: int, roles: dict[str, int], name: str) -> list[Statement]:
    from budget_robot.parsers import ParseError
    from budget_robot.parsers.tabular import detect_date_format, parse_amount, parse_date

    data = rows[header_idx + 1 :]
    fmt = detect_date_format([_cell(r, roles["date"]) for r in data if _cell(r, roles["date"]).strip()])
    default = PurePath(name).stem
    plan = bool({_norm(c) for c in rows[header_idx]} & PLAN_WORDS)
    # An export that shows every amount as positive (no sign for money out): withdrawals and fees are made negative.
    amounts = [a for a in (parse_amount(_cell(r, roles["amount"])) for r in data) if a is not None]
    unsigned = bool(amounts) and all(a >= 0 for a in amounts)
    by_account: dict[str, Statement] = {}
    for row in data:
        raw_date = _cell(row, roles["date"]).strip()
        amount = parse_amount(_cell(row, roles["amount"]))
        if not raw_date or amount is None:
            continue
        try:
            date = parse_date(raw_date, fmt)
        except ValueError:
            continue
        action_text = _cell(row, roles.get("action"))
        security = _cell(row, roles.get("security")).strip()
        action, flow, amount = classify(f"{action_text} {security}", amount)
        if unsigned and action in ("withdrawal", "fee"):
            amount, flow = -amount, (FLOW_WITHDRAWAL if action == "withdrawal" else FLOW_FEE)
        acct_name, account = _account(
            _cell(row, roles.get("account")), default, _cell(row, roles.get("account_name")), plan
        )
        st = by_account.setdefault(acct_name, Statement(account=account, match_by_last4=True))
        st.activity.append(
            Activity(
                date=date,
                action=action,
                flow=flow,
                amount=amount,
                symbol=_cell(row, roles.get("symbol")).strip("* "),
                security=security,
                quantity=parse_amount(_cell(row, roles.get("quantity"))),
                price=parse_amount(_cell(row, roles.get("price"))),
                description=action_text.strip(),
                account_key=account.key,
            )
        )
    if not by_account:
        raise ParseError("Found an investment activity header row but no activity under it.")
    for st in by_account.values():
        dates = [a.date for a in st.activity]
        st.start, st.end = min(dates), max(dates)
    return list(by_account.values())
