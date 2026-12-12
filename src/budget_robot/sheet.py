"""Reading and writing the Budget Sheet.

`SheetStore` is the small set of operations the worker needs. `GoogleSheetStore` talks to the Sheets API and
`MemorySheetStore` keeps tabs in memory for tests. `Book` builds the worker's view (rules, profiles, accounts,
known ids) on top of either.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from budget_robot import schema
from budget_robot.categorize import STATUS_REVIEW, STATUS_REVIEWED, Rule, clean_payee, to_decimal
from budget_robot.documents import BILL_NOTHING_DUE, BILL_UNPAID, STUB_WAITING, Bill, Paystub
from budget_robot.models import Account, Transaction, mask_numbers
from budget_robot.parsers.tabular import Profile
from budget_robot.recurring import Recurring

log = logging.getLogger(__name__)


class Formula(str):
    """A value written as a formula. Every other string is written as plain text."""


Row = dict[str, Any]


@dataclass
class Record:
    row: int  # 1-based Sheet row number
    values: dict[str, str]

    def get(self, key: str, default: str = "") -> str:
        value = self.values.get(key)
        return default if value is None else str(value)


class SheetStore(Protocol):
    def tab_names(self) -> list[str]: ...
    def add_tab(self, name: str, headers: list[str]) -> None: ...
    def header_cells(self, tab: str) -> list[str]:
        """The header row exactly as it reads in the Sheet."""
        ...

    def set_header_cells(self, tab: str, cells: list[str]) -> None: ...
    def read(self, tab: str) -> list[Record]: ...
    def append(self, tab: str, rows: list[Row]) -> int:
        """Append rows; return the Sheet row number of the first one."""
        ...

    def update(self, tab: str, updates: list[tuple[int, Row]]) -> None: ...
    def clear_rows(self, tab: str) -> None:
        """Remove every row below the header."""
        ...


def cell_value(value: Any) -> Any:
    """Turn a Python value into what's sent to Sheets. Text can never become a formula by accident."""
    if value is None:
        return ""
    if isinstance(value, Formula):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat(sep=" ", timespec="minutes") if isinstance(value, dt.datetime) else value.isoformat()
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "'"):
        return "'" + text
    return text


# ------------------------------------------------------------------------------------------------ in memory


class MemorySheetStore:
    def __init__(self) -> None:
        self.tabs: dict[str, list[list[Any]]] = {}

    def tab_names(self) -> list[str]:
        return list(self.tabs)

    def add_tab(self, name: str, headers: list[str]) -> None:
        self.tabs[name] = [[schema.label(h) for h in headers]]

    def header_cells(self, tab: str) -> list[str]:
        return [str(h) for h in self.tabs[tab][0]]

    def set_header_cells(self, tab: str, cells: list[str]) -> None:
        self.tabs[tab][0] = list(cells)

    def headers(self, tab: str) -> list[str]:
        return [schema.key_of(h) for h in self.tabs[tab][0]]

    def read(self, tab: str) -> list[Record]:
        rows = self.tabs[tab]
        headers = self.headers(tab)
        _check_header_row(tab, headers)
        out = []
        for i, row in enumerate(rows[1:], start=2):
            values = {h: ("" if j >= len(row) else _unquote(row[j])) for j, h in enumerate(headers)}
            out.append(Record(i, values))
        return out

    def append(self, tab: str, rows: list[Row]) -> int:
        headers = self.headers(tab)
        first = len(self.tabs[tab]) + 1
        for r in rows:
            self.tabs[tab].append([cell_value(r.get(h)) for h in headers])
        return first

    def clear_rows(self, tab: str) -> None:
        del self.tabs[tab][1:]

    def update(self, tab: str, updates: list[tuple[int, Row]]) -> None:
        headers = self.headers(tab)
        for row_number, values in updates:
            row = self.tabs[tab][row_number - 1]
            for key, value in values.items():
                j = headers.index(key)
                while len(row) <= j:
                    row.append("")
                row[j] = cell_value(value)


def _unquote(value: Any) -> str:
    text = str(value)
    if text.startswith("'"):
        return text[1:]
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return text


# ------------------------------------------------------------------------------------------------ Google


# Sheets allows 60 writes a minute; the client library retries 429s and 5xx with exponential backoff.
RETRIES = 6


class HeaderRowMissing(RuntimeError):
    """Row 1 of a tab isn't its header row (rows were inserted above it, or it was sorted or deleted).

    Every read and write finds columns by header name and rows by number, so nothing is read or written until the
    header is back in row 1.
    """


def _check_header_row(tab: str, keys: list[str]) -> None:
    expected = schema.TABS.get(tab)
    if expected and expected[0] not in keys:
        raise HeaderRowMissing(
            f"Row 1 of the {tab} tab isn't its header row (expected a {schema.label(expected[0])!r} column). "
            "Put the header row back in row 1; nothing is written to the Sheet until then."
        )


class GoogleSheetStore:
    def __init__(self, service: Any, spreadsheet_id: str) -> None:
        self.api = service.spreadsheets()
        self.id = spreadsheet_id
        self._headers: dict[str, list[str]] = {}

    def _sheet_ids(self) -> dict[str, int]:
        meta = self.api.get(spreadsheetId=self.id, fields="sheets.properties").execute(num_retries=RETRIES)
        return {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}

    def tab_names(self) -> list[str]:
        return list(self._sheet_ids())

    def add_tab(self, name: str, headers: list[str]) -> None:
        reply = self.api.batchUpdate(
            spreadsheetId=self.id,
            body={"requests": [{"addSheet": {"properties": {"title": name, "gridProperties": {"frozenRowCount": 1}}}}]},
        ).execute(num_retries=RETRIES)
        sheet_id = reply["replies"][0]["addSheet"]["properties"]["sheetId"]
        self.api.values().update(
            spreadsheetId=self.id,
            range=f"'{name}'!A1",
            valueInputOption="RAW",
            body={"values": [[schema.label(h) for h in headers]]},
        ).execute(num_retries=RETRIES)
        requests: list[dict[str, Any]] = [
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                    "fields": "userEnteredFormat.textFormat.bold",
                }
            }
        ]
        money = {
            "amount",
            "balance",
            "monthly_target",
            "this_month",
            "last_month",
            "avg_12_months",
            "suggested_target",
            "remaining_this_month",
            "national_avg_monthly",
            "typical_amount",
            "latest_amount",
            "yearly_cost",
            "amount_due",
            "gross",
            "taxes",
            "deductions",
            "net",
            "ytd_gross",
            "ytd_net",
        }
        dates = {"date", "balance_date", "first_charge", "last_charge", "next_expected", "bill_date", "due_date"}
        dates |= {"paid_on", "pay_date", "deposited_on", "period_start", "period_end"}
        for j, col in enumerate(headers):
            if col in dates:
                fmt = {"type": "DATE", "pattern": "yyyy-mm-dd"}
            elif col.endswith("_share"):
                fmt = {"type": "PERCENT", "pattern": "0.0%"}
            elif col in money:
                fmt = {"type": "NUMBER", "pattern": "#,##0.00"}
            else:
                continue
            requests.append(
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 1,
                            "startColumnIndex": j,
                            "endColumnIndex": j + 1,
                        },
                        "cell": {"userEnteredFormat": {"numberFormat": fmt}},
                        "fields": "userEnteredFormat.numberFormat",
                    }
                }
            )
        if name == schema.RESEARCH and "decision" in headers:
            j = headers.index("decision")
            requests.append(
                {
                    "setDataValidation": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 1,
                            "startColumnIndex": j,
                            "endColumnIndex": j + 1,
                        },
                        "rule": {
                            "condition": {
                                "type": "ONE_OF_LIST",
                                "values": [{"userEnteredValue": "accept"}, {"userEnteredValue": "reject"}],
                            },
                            "showCustomUi": True,
                            "strict": False,
                        },
                    }
                }
            )
        self.api.batchUpdate(spreadsheetId=self.id, body={"requests": requests}).execute(num_retries=RETRIES)
        self._headers[name] = list(headers)

    def format_tabs(self) -> int:
        """Apply sheet_format's look to every tab the worker knows. Returns the number of tabs styled."""
        from budget_robot.sheet_format import PROTECT_NOTE, format_requests

        meta = self.api.get(
            spreadsheetId=self.id,
            fields="sheets(properties(sheetId,title),conditionalFormats,bandedRanges,"
            "protectedRanges(protectedRangeId,description))",
        ).execute(num_retries=RETRIES)
        requests: list[dict[str, Any]] = []
        styled = 0
        for s in meta.get("sheets", []):
            title = s["properties"]["title"]
            if title not in schema.TABS:
                continue
            headers = self.headers(title)
            if not headers:
                continue
            requests += format_requests(
                title,
                headers,
                s["properties"]["sheetId"],
                old_rules=len(s.get("conditionalFormats", [])),
                old_bandings=[b["bandedRangeId"] for b in s.get("bandedRanges", [])],
                # Only the protections it added itself; any you set up are left alone.
                old_protections=[
                    p["protectedRangeId"] for p in s.get("protectedRanges", []) if p.get("description") == PROTECT_NOTE
                ],
            )
            styled += 1
        if requests:
            self.api.batchUpdate(spreadsheetId=self.id, body={"requests": requests}).execute(num_retries=RETRIES)
        return styled

    def _read_values(self, tab: str) -> list[list[Any]]:
        result = (
            self.api.values()
            .get(
                spreadsheetId=self.id,
                range=f"'{tab}'",
                valueRenderOption="UNFORMATTED_VALUE",
                dateTimeRenderOption="FORMATTED_STRING",
            )
            .execute(num_retries=RETRIES)
        )
        values: list[list[Any]] = result.get("values", [])
        return values

    def headers(self, tab: str) -> list[str]:
        if tab not in self._headers:
            self._headers[tab] = [schema.key_of(h) for h in self.header_cells(tab)]
        return self._headers[tab]

    def header_cells(self, tab: str) -> list[str]:
        result = self.api.values().get(spreadsheetId=self.id, range=f"'{tab}'!1:1").execute(num_retries=RETRIES)
        values = result.get("values", [])
        return [str(h).strip() for h in values[0]] if values else []

    def set_header_cells(self, tab: str, cells: list[str]) -> None:
        self.api.values().update(
            spreadsheetId=self.id, range=f"'{tab}'!A1", valueInputOption="RAW", body={"values": [cells]}
        ).execute(num_retries=RETRIES)
        self._headers[tab] = [schema.key_of(h) for h in cells]

    def read(self, tab: str) -> list[Record]:
        values = self._read_values(tab)
        if not values:
            return []
        headers = [schema.key_of(h) for h in values[0]]
        _check_header_row(tab, headers)
        self._headers[tab] = headers
        out = []
        for i, row in enumerate(values[1:], start=2):
            out.append(Record(i, {h: ("" if j >= len(row) else _unquote(row[j])) for j, h in enumerate(headers)}))
        return out

    def _current_headers(self, tab: str) -> list[str]:
        """Row 1 as it is now, checked to still be the header row, and the cached column keys refreshed."""
        headers = [schema.key_of(h) for h in self.header_cells(tab)]
        _check_header_row(tab, headers)
        self._headers[tab] = headers
        return headers

    def _grid(self, tab: str) -> tuple[int, int]:
        """(sheetId, rowCount) of a tab."""
        meta = self.api.get(spreadsheetId=self.id, fields="sheets.properties").execute(num_retries=RETRIES)
        for sheet in meta.get("sheets", []):
            props = sheet["properties"]
            if props["title"] == tab:
                return props["sheetId"], int(props.get("gridProperties", {}).get("rowCount", 0))
        raise KeyError(tab)

    def append(self, tab: str, rows: list[Row]) -> int:
        """Write rows right after the last used row and return the first one's row number.

        Not values.append: its table detection decides where "the end" is, and it once put a whole import above the
        header row. Here the row number is worked out from the data itself, and row 1 is checked first.
        """
        if not rows:
            return 0
        headers = self._current_headers(tab)
        width = schema.col_letter(max(len(headers), 1) - 1)
        used = (
            self.api.values()
            .get(spreadsheetId=self.id, range=f"'{tab}'!A:{width}", valueRenderOption="UNFORMATTED_VALUE")
            .execute(num_retries=RETRIES)
            .get("values", [])
        )
        first = max(len(used), 1) + 1
        last = first + len(rows) - 1
        sheet_id, row_count = self._grid(tab)
        if last > row_count:
            self.api.batchUpdate(
                spreadsheetId=self.id,
                body={
                    "requests": [
                        {"appendDimension": {"sheetId": sheet_id, "dimension": "ROWS", "length": last - row_count}}
                    ]
                },
            ).execute(num_retries=RETRIES)
        body = {"values": [[cell_value(r.get(h)) for h in headers] for r in rows]}
        self.api.values().update(
            spreadsheetId=self.id, range=f"'{tab}'!A{first}", valueInputOption="USER_ENTERED", body=body
        ).execute(num_retries=RETRIES)
        return first

    def clear_rows(self, tab: str) -> None:
        self.api.values().clear(spreadsheetId=self.id, range=f"'{tab}'!A2:ZZ", body={}).execute(num_retries=RETRIES)

    def update(self, tab: str, updates: list[tuple[int, Row]]) -> None:
        if not updates:
            return
        headers = self._current_headers(tab)
        data = []
        for row_number, values in updates:
            for key, value in values.items():
                col = schema.col_letter(headers.index(key))
                data.append({"range": f"'{tab}'!{col}{row_number}", "values": [[cell_value(value)]]})
        self.api.values().batchUpdate(
            spreadsheetId=self.id, body={"valueInputOption": "USER_ENTERED", "data": data}
        ).execute(num_retries=RETRIES)


# ------------------------------------------------------------------------------------------------ the worker's view


def parse_sheet_date(value: str) -> dt.date | None:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%d %H:%M", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def truthy(value: str) -> bool | None:
    v = value.strip().lower()
    if v in ("true", "yes", "y", "1", "x"):
        return True
    if v in ("false", "no", "n", "0"):
        return False
    return None


class Book:
    """The worker's view of the Sheet."""

    def __init__(self, store: SheetStore) -> None:
        self.store = store

    # -- template

    def ensure_template(self) -> list[str]:
        """Add any missing tabs, seeded with defaults. Returns the tabs that were added."""
        existing = set(self.store.tab_names())
        added = []
        for tab in schema.TAB_ORDER:
            if tab in existing:
                continue
            self.store.add_tab(tab, schema.TABS[tab])
            added.append(tab)
            if tab == schema.CATEGORIES:
                self.store.append(
                    tab, [{"category": c, "subcategory": s, "kind": k} for c, s, k in schema.DEFAULT_CATEGORIES]
                )
            if tab == schema.BUDGET:
                parents = []
                for c, _s, k in schema.DEFAULT_CATEGORIES:
                    if k == "expense" and c not in parents:
                        parents.append(c)
                rows = []
                for i, c in enumerate(parents, start=2):
                    formulas = {k: Formula(v) for k, v in schema.budget_formulas(i, c).items()}
                    national = schema.BENCHMARKS.get(c)
                    rows.append(
                        {
                            "category": c,
                            "monthly_target": "",
                            **formulas,
                            "national_avg_monthly": national[0] if national else "",
                            "national_share": national[1] if national else "",
                        }
                    )
                self.store.append(tab, rows)
        return added

    def relabel_headers(self) -> list[str]:
        """Show plain-text names in header rows written by earlier versions (monthly_target -> Monthly target).

        Your own columns are left as they are. Returns the tabs changed.
        """
        changed = []
        existing = set(self.store.tab_names())
        for tab, keys in schema.TABS.items():
            if tab not in existing:
                continue
            cells = self.store.header_cells(tab)
            _check_header_row(tab, [schema.key_of(c) for c in cells])  # never "relabel" a data row
            known = set(keys)
            wanted = [schema.label(schema.key_of(c)) if schema.key_of(c) in known else c for c in cells]
            if wanted != cells:
                self.store.set_header_cells(tab, wanted)
                changed.append(tab)
        return changed

    def restyle(self) -> None:
        """Re-apply colors, formats and dropdowns, if the store supports it (the Google one does)."""
        format_tabs = getattr(self.store, "format_tabs", None)
        if format_tabs is None:
            return
        try:
            format_tabs()
        except Exception:  # how it looks must never stop an import
            log.warning("Couldn't format the Sheet", exc_info=True)

    def refresh_budget_formulas(self) -> int:
        """Rewrite the formula columns of existing Budget rows, so formula fixes reach Sheets made earlier."""
        updates: list[tuple[int, Row]] = []
        for r in self.store.read(schema.BUDGET):
            if r.get("category").strip():
                updates.append(
                    (
                        r.row,
                        {k: Formula(v) for k, v in schema.budget_formulas(r.row, r.get("category").strip()).items()},
                    )
                )
        self.store.update(schema.BUDGET, updates)
        return len(updates)

    def reclean_payees(self) -> int:
        """Re-run payee clean-up on rows you haven't marked reviewed, after the clean-up improves.

        Research rows still waiting for a merchant name that no longer exists are removed. Returns rows changed.
        """
        updates: list[tuple[int, Row]] = []
        waiting: set[str] = set()
        for r in self.store.read(schema.TRANSACTIONS):
            payee = r.get("payee")
            if r.get("status") != STATUS_REVIEWED and r.get("payee_raw").strip():
                new = clean_payee(r.get("payee_raw"), r.get("memo"))
                if new != payee:
                    updates.append((r.row, {"payee": new}))
                    payee = new
            if r.get("status") == STATUS_REVIEW and not r.get("category").strip():
                waiting.add(" ".join(payee.upper().split()))
        self.store.update(schema.TRANSACTIONS, updates)
        if updates and schema.RESEARCH in self.store.tab_names():
            records = self.store.read(schema.RESEARCH)
            keep = [
                r
                for r in records
                if r.get("decision").strip() or r.get("status") != "waiting for you" or r.get("key") in waiting
            ]
            if len(keep) != len(records):
                headers = schema.TABS[schema.RESEARCH]
                self.store.clear_rows(schema.RESEARCH)
                if keep:
                    self.store.append(schema.RESEARCH, [{h: r.get(h) for h in headers} for r in keep])
        return len(updates)

    def redact_numbers(self) -> int:
        """Mask long digit runs left in payee_raw and memo by earlier versions. Returns rows changed."""
        updates: list[tuple[int, Row]] = []
        for r in self.store.read(schema.TRANSACTIONS):
            changed = {k: mask_numbers(r.get(k)) for k in ("payee_raw", "memo") if mask_numbers(r.get(k)) != r.get(k)}
            if changed:
                updates.append((r.row, dict(changed)))
        self.store.update(schema.TRANSACTIONS, updates)
        return len(updates)

    def clear_unanswered_research(self) -> int:
        """Remove Research rows with no suggestion, no search and no decision, so they're asked about again."""
        records = self.store.read(schema.RESEARCH)
        keep = [
            r
            for r in records
            if r.get("suggested_category").strip() or r.get("searched_at").strip() or r.get("decision").strip()
        ]
        if len(keep) == len(records):
            return 0
        headers = schema.TABS[schema.RESEARCH]
        self.store.clear_rows(schema.RESEARCH)
        if keep:
            self.store.append(schema.RESEARCH, [{h: r.get(h) for h in headers} for r in keep])
        return len(records) - len(keep)

    # -- reads

    def rules(self) -> list[Rule]:
        out = []
        for _i, r in enumerate(self.store.read(schema.RULES)):
            if not r.get("pattern").strip():
                continue
            out.append(
                Rule(
                    id=r.get("id") or f"row{r.row}",
                    pattern=r.get("pattern").strip(),
                    match_type=r.get("match_type"),
                    category=r.get("category").strip(),
                    subcategory=r.get("subcategory").strip(),
                    min_amount=to_decimal(r.get("min_amount")),
                    max_amount=to_decimal(r.get("max_amount")),
                    account=r.get("account").strip(),
                    created_by=r.get("created_by") or "you",
                )
            )
        return out

    def profiles(self) -> dict[str, Profile]:
        out = {}
        for r in self.store.read(schema.PROFILES):
            fp = r.get("fingerprint").strip()
            if not fp:
                continue
            try:
                columns = {k: int(v) for k, v in json.loads(r.get("columns") or "{}").items()}
            except (ValueError, TypeError, AttributeError):
                continue
            negate = truthy(r.get("negate"))
            out[fp] = Profile(
                fingerprint=fp,
                name=r.get("name"),
                account=r.get("account").strip(),
                institution=r.get("institution").strip(),
                negate=bool(negate),
                date_format=r.get("date_format"),
                columns=columns,
                created_by=r.get("created_by") or "auto",
                negate_confirmed=negate is not None,
            )
        return out

    def accounts(self) -> dict[str, Record]:
        return {r.get("key"): r for r in self.store.read(schema.ACCOUNTS) if r.get("key")}

    def imported_checksums(self) -> set[str]:
        return {r.get("md5") for r in self.store.read(schema.IMPORTS) if r.get("md5") and r.get("status") == "imported"}

    def transactions(self) -> list[Record]:
        return self.store.read(schema.TRANSACTIONS)

    def categories(self) -> list[tuple[str, str, str]]:
        """(category, subcategory, kind) from the Categories tab."""
        out = []
        for r in self.store.read(schema.CATEGORIES):
            if r.get("category").strip():
                out.append((r.get("category").strip(), r.get("subcategory").strip(), r.get("kind").strip()))
        return out

    # -- writes

    def fill_targets(self, overwrite: bool = False) -> list[tuple[str, Decimal]]:
        """Copy each category's suggested target (its 12-month average, rounded up to $10) into monthly_target.

        Only blank targets are filled unless overwrite is set. Returns what was set.
        """
        updates: list[tuple[int, Row]] = []
        done: list[tuple[str, Decimal]] = []
        for r in self.store.read(schema.BUDGET):
            suggested = to_decimal(r.get("suggested_target"))
            if suggested is None or suggested <= 0:
                continue
            if r.get("monthly_target").strip() and not overwrite:
                continue
            updates.append((r.row, {"monthly_target": suggested}))
            done.append((r.get("category"), suggested))
        self.store.update(schema.BUDGET, updates)
        return done

    def add_rule(
        self,
        *,
        id: str,
        pattern: str,
        match_type: str,
        category: str,
        subcategory: str = "",
        created_by: str = "you",
        notes: str = "",
    ) -> None:
        """Add a rule, unless one with this id is already there."""
        self.add_rules(
            [
                {
                    "id": id,
                    "pattern": pattern,
                    "match_type": match_type,
                    "category": category,
                    "subcategory": subcategory,
                    "created_by": created_by,
                    "notes": notes,
                }
            ]
        )

    def add_rules(self, rules: list[Row]) -> int:
        """Add rules whose id isn't in the Rules tab yet, with one read and one write however many there are.

        (One read per rule ran into Sheets' 60-reads-a-minute quota when hundreds of Research rows were accepted.)
        Returns how many were added.
        """
        if not rules:
            return 0
        have = {r.get("id") for r in self.store.read(schema.RULES)}
        new: list[Row] = []
        for rule in rules:
            rid = str(rule.get("id", ""))
            if rid and rid not in have:
                have.add(rid)
                new.append(rule)
        self.store.append(schema.RULES, new)
        return len(new)

    def document_keys(self) -> set[str]:
        """Keys of the bills and pay stubs already in the Sheet."""
        return {r.get("key") for tab in (schema.BILLS, schema.PAYSTUBS) for r in self.store.read(tab) if r.get("key")}

    def add_bill(self, bill: Bill, source_file: str, now: dt.datetime) -> None:
        status = BILL_UNPAID if bill.amount_due > 0 else BILL_NOTHING_DUE
        self.store.append(
            schema.BILLS,
            [
                {
                    "provider": bill.provider,
                    "bill_date": bill.bill_date,
                    "due_date": bill.due_date,
                    "amount_due": bill.amount_due,
                    "status": status,
                    "category": bill.category,
                    "subcategory": bill.subcategory,
                    "usage": bill.usage,
                    "period_start": bill.period_start,
                    "period_end": bill.period_end,
                    "last4": bill.last4,
                    "source_file": source_file,
                    "imported_at": now,
                    "key": bill.key,
                }
            ],
        )

    def add_paystub(self, stub: Paystub, source_file: str, now: dt.datetime) -> None:
        self.store.append(
            schema.PAYSTUBS,
            [
                {
                    "employer": stub.employer,
                    "pay_date": stub.pay_date,
                    "gross": stub.gross,
                    "taxes": stub.tax_total,
                    "deductions": stub.deduction_total,
                    "net": stub.net,
                    "status": STUB_WAITING,
                    "ytd_gross": stub.ytd_gross,
                    "ytd_net": stub.ytd_net,
                    "details": stub.details,
                    "period_start": stub.period_start,
                    "period_end": stub.period_end,
                    "source_file": source_file,
                    "imported_at": now,
                    "key": stub.key,
                }
            ],
        )

    def add_profile(self, p: Profile, negate_unknown: bool = False) -> None:
        """Save a layout. With negate_unknown, negate is left blank for you to fill in."""
        self.store.append(
            schema.PROFILES,
            [
                {
                    "fingerprint": p.fingerprint,
                    "name": p.name,
                    "account": p.account,
                    "institution": p.institution,
                    "negate": "" if negate_unknown else p.negate,
                    "date_format": p.date_format,
                    "columns": p.columns_json(),
                    "created_by": "auto",
                }
            ],
        )

    def add_transactions(self, txns: list[Transaction], now: dt.datetime) -> int:
        """Append transactions; return the row number of the first."""
        if not txns:
            return 0
        return self.store.append(
            schema.TRANSACTIONS,
            [
                {
                    "id": t.id,
                    "date": t.date,
                    "month": t.month,
                    "account": t.account,
                    "payee": t.payee,
                    "amount": t.amount,
                    "category": t.category,
                    "subcategory": t.subcategory,
                    "status": t.status,
                    "confidence": t.confidence,
                    "transfer_id": t.transfer_id,
                    "notes": t.notes,
                    "payee_raw": t.payee_raw,
                    "memo": t.memo,
                    "source_file": t.source_file,
                    "imported_at": now,
                    "ai_category": t.category,
                    "rule_id": t.rule_id,
                }
                for t in txns
            ],
        )

    def update_transactions(self, updates: list[tuple[int, Transaction]]) -> None:
        self.store.update(
            schema.TRANSACTIONS,
            [
                (
                    row,
                    {
                        "category": t.category,
                        "subcategory": t.subcategory,
                        "status": t.status,
                        "confidence": t.confidence,
                        "transfer_id": t.transfer_id,
                        "ai_category": t.category,
                    },
                )
                for row, t in updates
            ],
        )

    def upsert_account(
        self,
        account: Account,
        name: str,
        balance: Decimal | None,
        balance_date: dt.date | None,
        now: dt.datetime,
        known: dict[str, Record],
        source: str = "statements",
    ) -> None:
        rec = known.get(account.key)
        if rec is None:
            row = {
                "account": name,
                "institution": account.institution,
                "type": account.type,
                "last4": account.last4,
                "balance": balance,
                "balance_date": balance_date,
                "source": source,
                "updated_at": now,
                "key": account.key,
            }
            self.store.append(schema.ACCOUNTS, [row])
            known[account.key] = Record(-1, {k: str(cell_value(v)) for k, v in row.items()})
            return
        if balance is None or balance_date is None or rec.row < 0:
            return
        current = parse_sheet_date(rec.get("balance_date"))
        if current is None or balance_date >= current:
            self.store.update(
                schema.ACCOUNTS, [(rec.row, {"balance": balance, "balance_date": balance_date, "updated_at": now})]
            )
            rec.values.update({"balance": str(balance), "balance_date": balance_date.isoformat()})

    def write_subscriptions(self, found: list[Recurring]) -> None:
        """Rebuild the Subscriptions tab, keeping your decision and notes for rows that are still there."""
        kept = {
            r.get("key"): (r.get("decision"), r.get("notes"))
            for r in self.store.read(schema.SUBSCRIPTIONS)
            if r.get("key")
        }
        rows: list[Row] = []
        for s in found:
            decision, notes = kept.pop(s.key, ("", ""))
            rows.append(
                {
                    "payee": s.payee,
                    "cadence": s.cadence,
                    "typical_amount": s.typical_amount,
                    "latest_amount": s.latest_amount,
                    "yearly_cost": s.yearly_cost,
                    "status": s.status,
                    "flags": ", ".join(s.flags),
                    "decision": decision,
                    "notes": notes,
                    "category": s.category,
                    "charges": s.charges,
                    "first_charge": s.first_charge,
                    "last_charge": s.last_charge,
                    "next_expected": s.next_expected,
                    "key": s.key,
                }
            )
        # A row you decided on that no longer shows up (for example, it stopped) stays, marked as gone.
        for key, (decision, notes) in kept.items():
            if decision or notes:
                payee, cadence, amount = ([*key.split("|"), "", "", ""])[:3]
                rows.append(
                    {
                        "payee": payee.title(),
                        "cadence": cadence,
                        "typical_amount": amount,
                        "status": "no longer seen",
                        "decision": decision,
                        "notes": notes,
                        "key": key,
                    }
                )
        self.store.clear_rows(schema.SUBSCRIPTIONS)
        if rows:
            self.store.append(schema.SUBSCRIPTIONS, rows)

    def log_import(
        self,
        *,
        now: dt.datetime,
        file_name: str,
        status: str,
        rows_added: int = 0,
        duplicates: int = 0,
        accounts: str = "",
        message: str = "",
        file_id: str = "",
        md5: str = "",
    ) -> None:
        self.store.append(
            schema.IMPORTS,
            [
                {
                    "imported_at": now,
                    "file_name": file_name,
                    "status": status,
                    "rows_added": rows_added,
                    "duplicates": duplicates,
                    "accounts": accounts,
                    "message": message,
                    "file_id": file_id,
                    "md5": md5,
                }
            ],
        )
