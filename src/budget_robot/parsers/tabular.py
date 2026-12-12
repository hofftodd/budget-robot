"""CSV, XLSX and XLS statements.

Every bank lays out its spreadsheet differently, so each layout gets a *profile*: which column holds the date, the
payee, the amount (or separate debit and credit columns), and how dates are written. A profile is recognised by a
fingerprint of the header row. Known layouts come from the Profiles tab; a new layout is worked out here from
common column names and saved there, where you can set its account name or flip its signs. (In Phase 2 the model
proposes a profile for layouts these rules can't read.)

Note that many banks' ".xls" downloads are really HTML or tab-separated text; those are read too.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import PurePath

from budget_robot.models import Account, Statement, Transaction, mask_account
from budget_robot.parsers import ParseError

# Column roles and the header names that mean them, best match first.
ALIASES: dict[str, list[str]] = {
    "date": [
        "date",
        "posted date",
        "posting date",
        "post date",
        "transaction date",
        "trans date",
        "trans. date",
        "effective date",
    ],
    "description": [
        "description",
        "payee",
        "merchant",
        "name",
        "transaction description",
        "details",
        "original description",
        "merchant name",
    ],
    "amount": ["amount", "transaction amount", "amount ($)", "amount (usd)", "net amount"],
    "debit": [
        "debit",
        "debits",
        "withdrawal",
        "withdrawals",
        "withdrawal amount",
        "debit amount",
        "money out",
        "amount debit",
    ],
    "credit": [
        "credit",
        "credits",
        "deposit",
        "deposits",
        "deposit amount",
        "credit amount",
        "money in",
        "amount credit",
    ],
    "memo": ["memo", "notes", "note", "additional info", "extended description"],
    "balance": ["balance", "running balance", "running bal.", "available balance"],
    "account": ["account", "account name", "account number", "account #"],
    "type": ["type", "transaction type"],
}

DATE_FORMATS = [
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%m-%d-%Y",
    "%m-%d-%y",
    "%d/%m/%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y%m%d",
]

HEADER_SCAN_ROWS = 25


def normalize(cell: str) -> str:
    return " ".join(cell.strip().lower().replace("_", " ").split())


def fingerprint(header: list[str]) -> str:
    joined = "|".join(normalize(c) for c in header if c.strip())
    return hashlib.sha256(joined.encode()).hexdigest()[:12]


@dataclass
class Profile:
    fingerprint: str
    name: str = ""
    account: str = ""  # fixed account name for files with no account column
    institution: str = ""
    negate: bool = False  # True for exports where money out is positive (common on credit cards)
    date_format: str = ""
    columns: dict[str, int] = field(default_factory=dict)  # role -> column index
    created_by: str = "auto"
    negate_confirmed: bool = True  # False while negate is blank in the Profiles tab

    def columns_json(self) -> str:
        return json.dumps(self.columns, sort_keys=True)


# ---------------------------------------------------------------- reading cells


def _cell_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return repr(value) if not value.is_integer() else str(int(value))
    return str(value).strip()


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def read_csv(data: bytes) -> list[list[str]]:
    text = _decode_text(data)
    sample = text[:4096]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]


class _TableHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def read_html_table(data: bytes) -> list[list[str]]:
    parser = _TableHTML()
    parser.feed(_decode_text(data))
    return parser.rows


def read_xlsx(data: bytes) -> list[list[list[str]]]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return [[[_cell_str(v) for v in row] for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets]


def read_xls(data: bytes) -> list[list[list[str]]]:
    import xlrd

    book = xlrd.open_workbook(file_contents=data)
    sheets = []
    for sh in book.sheets():
        rows = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode).date().isoformat())
                else:
                    row.append(_cell_str(cell.value))
            rows.append(row)
        sheets.append(rows)
    return sheets


def read_tables(data: bytes, name: str) -> list[list[list[str]]]:
    """Every table in the file (one per worksheet), as rows of strings."""
    ext = PurePath(name).suffix.lower()
    head = data[:512].lstrip().lower()
    if head.startswith((b"<", b"\xef\xbb\xbf<")) and (b"<table" in data[:200000].lower() or b"<html" in head):
        return [read_html_table(data)]
    if ext == ".xlsx" or data[:2] == b"PK":
        try:
            return read_xlsx(data)
        except Exception as e:
            raise ParseError(f"Couldn't open the Excel file: {e}") from e
    if ext == ".xls" and data[:4] == b"\xd0\xcf\x11\xe0":
        try:
            return read_xls(data)
        except Exception as e:
            raise ParseError(f"Couldn't open the .xls file: {e}") from e
    return [read_csv(data)]  # CSV, and ".xls" files that are really text


# ---------------------------------------------------------------- layout detection


def _match_roles(header: list[str]) -> dict[str, int]:
    cells = [normalize(c) for c in header]
    found: dict[str, int] = {}
    used: set[int] = set()
    for role, names in ALIASES.items():
        for alias in names:
            if alias in cells:
                idx = cells.index(alias)
                if idx not in used:
                    found[role] = idx
                    used.add(idx)
                    break
    return found


def _usable(roles: dict[str, int]) -> bool:
    return "date" in roles and "description" in roles and ("amount" in roles or "debit" in roles or "credit" in roles)


def find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        roles = _match_roles(row)
        if _usable(roles):
            return i, roles
    return None


def parse_date(value: str, fmt: str) -> dt.date:
    value = value.strip()
    if fmt == "%Y-%m-%d":
        value = value[:10]  # also accepts ISO timestamps
    return dt.datetime.strptime(value, fmt).date()


def detect_date_format(values: list[str]) -> str:
    values = [v for v in values if v.strip()]
    if not values:
        raise ParseError("The date column is empty.")
    best, best_count = "", 0
    for fmt in DATE_FORMATS:
        count = 0
        for v in values:
            try:
                parse_date(v, fmt)
                count += 1
            except ValueError:
                pass
        if count > best_count:
            best, best_count = fmt, count
        if count == len(values):
            return fmt
    # Footer rows such as "Total" can't parse; accept a format that reads nearly every row.
    if best_count >= max(1, int(len(values) * 0.8)):
        return best
    raise ParseError(f"Couldn't work out how dates are written (for example {values[0]!r}).")


_AMOUNT_JUNK = re.compile(r"[\s$€£,]")


def parse_amount(value: str) -> Decimal | None:
    v = value.strip()
    if not v or v in ("-", "--"):
        return None
    negative = False
    if v.startswith("(") and v.endswith(")"):
        negative, v = True, v[1:-1]
    upper = v.upper()
    if upper.endswith("CR"):
        v = v[:-2]
    elif upper.endswith("DR"):
        negative, v = True, v[:-2]
    v = _AMOUNT_JUNK.sub("", v)
    if v.startswith("+"):
        v = v[1:]
    try:
        amount = Decimal(v)
    except InvalidOperation:
        return None
    return -amount if negative else amount


def build_profile(rows: list[list[str]], header_idx: int, roles: dict[str, int]) -> Profile:
    header = rows[header_idx]
    dates = [r[roles["date"]] for r in rows[header_idx + 1 :] if len(r) > roles["date"]]
    return Profile(
        fingerprint=fingerprint(header),
        name=" / ".join(c for c in header if c.strip())[:80],
        date_format=detect_date_format(dates),
        columns=roles,
    )


# ---------------------------------------------------------------- parsing


class SignCheckNeeded(ParseError):
    """A new layout where most amounts are positive: it may be a card export that shows charges as positive.

    Importing with the wrong signs would be hard to undo, so the file is held until the layout's negate setting is
    confirmed in the Profiles tab. The profile is attached so it can be saved there.
    """

    def __init__(self, profile: Profile) -> None:
        super().__init__(
            "Most amounts in this file are positive, so it may be a card export that shows charges as positive. "
            "In the Profiles tab, set negate to TRUE (charges are positive) or FALSE (they're already negative) "
            "for this layout, then move the file back to New/."
        )
        self.profile = profile


@dataclass
class TabularResult:
    statements: list[Statement]
    profile: Profile
    new_profile: bool  # the layout wasn't in the Profiles tab yet
    notes: list[str] = field(default_factory=list)


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx]


def parse(data: bytes, name: str, profiles: dict[str, Profile], today: dt.date | None = None) -> TabularResult:
    from budget_robot.parsers import invest_table

    tables = read_tables(data, name)
    for rows in tables:
        layout = invest_table.find_layout(rows)
        if layout is not None:
            kind, idx, roles_found = layout
            if kind == "positions":
                statements = invest_table.parse_positions(rows, idx, roles_found, name, today or dt.date.today())
            else:
                statements = invest_table.parse_activity(rows, idx, roles_found, name)
            if statements:
                return TabularResult(statements, Profile(fingerprint=fingerprint(rows[idx])), new_profile=False)
        hit = find_header(rows)
        if hit is None:
            # A known profile may name columns these rules don't recognise.
            for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
                if fingerprint(row) in profiles:
                    hit = (i, profiles[fingerprint(row)].columns)
                    break
        if hit is None:
            continue
        header_idx, roles = hit
        fp = fingerprint(rows[header_idx])
        known = profiles.get(fp)
        profile = known or build_profile(rows, header_idx, roles)
        if not profile.date_format:
            dates = [r[profile.columns["date"]] for r in rows[header_idx + 1 :] if len(r) > profile.columns["date"]]
            profile.date_format = detect_date_format(dates)
        return _rows_to_statements(rows[header_idx + 1 :], profile, name, new_profile=known is None)
    raise ParseError(
        "Couldn't find a header row with a date, a description and an amount. Add this layout to the Profiles "
        "tab, or wait for Phase 2, where the model works out new layouts."
    )


def _rows_to_statements(rows: list[list[str]], profile: Profile, name: str, new_profile: bool) -> TabularResult:
    cols = profile.columns
    default_account = profile.account or PurePath(name).stem
    by_account: dict[str, Statement] = {}
    positives = total = 0
    for row in rows:
        raw_date = _cell(row, cols.get("date"))
        if not raw_date.strip():
            continue
        try:
            date = parse_date(raw_date, profile.date_format)
        except ValueError:
            continue  # footer, subtotal or section label
        if "amount" in cols:
            amount = parse_amount(_cell(row, cols["amount"]))
        else:
            debit = parse_amount(_cell(row, cols.get("debit")))
            credit = parse_amount(_cell(row, cols.get("credit")))
            amount = None if debit is None and credit is None else (credit or Decimal(0)) - abs(debit or Decimal(0))
        if amount is None:
            continue
        if profile.negate:
            amount = -amount
        total += 1
        positives += amount > 0

        raw_account = _cell(row, cols.get("account"))
        account_name = profile.account or raw_account or default_account
        if account_name not in by_account:
            last4 = mask_account(raw_account) if raw_account and any(ch.isdigit() for ch in raw_account) else ""
            if last4 and account_name == raw_account:
                account_name = f"{profile.institution or 'Account'} ••{last4}".strip()
            acct = Account(institution=profile.institution, last4=last4, type="", name=account_name)
            by_account[account_name] = Statement(account=acct)
        st = by_account[account_name]
        st.transactions.append(
            Transaction(
                date=date,
                amount=amount,
                payee_raw=_cell(row, cols.get("description")),
                memo=_cell(row, cols.get("memo")),
                account=st.account.label,
                account_key=f"table|{account_name}",
                txn_type=_cell(row, cols.get("type")),
            )
        )
        balance = parse_amount(_cell(row, cols.get("balance")))
        if balance is not None and (st.balance_date is None or date >= st.balance_date):
            st.balance, st.balance_date = balance, date
    if not by_account:
        raise ParseError("Found the header row but no transactions under it.")
    if (new_profile or not profile.negate_confirmed) and total >= 3 and positives / total >= 0.7:
        raise SignCheckNeeded(profile)
    for st in by_account.values():
        dates = [t.date for t in st.transactions]
        st.start, st.end = min(dates), max(dates)
    return TabularResult(list(by_account.values()), profile, new_profile)
