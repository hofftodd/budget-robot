"""How the Budget Sheet looks: colors, number formats, column widths, dropdowns and highlights.

`format_requests` builds Sheets API requests for one tab from its actual header row, so columns are found by name
wherever they are. The worker applies them when it starts and after imports. It manages the banding and the
conditional formatting of its own tabs (they're replaced each time); everything else you change by hand is kept
unless it's one of the properties set here.
"""

from __future__ import annotations

from typing import Any

from budget_robot import schema
from budget_robot.models import FLOWS

Request = dict[str, Any]


def rgb(hex_color: str) -> dict[str, float]:
    h = hex_color.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


HEADER_BG = "#1F3A5F"
HEADER_FG = "#FFFFFF"
BAND_LIGHT = "#F4F7FB"
INPUT_BG = "#FFF8E1"  # columns you fill in
REVIEW_BG = "#FFF1CC"
GOOD_BG = "#E3F4E8"
BAD_BG = "#FCE4E2"
RED = "#B3261E"
GREEN = "#1E7B34"
MUTED = "#6B7280"

# Listed in the field mask but not in the cell, the colors go back to the default (black); bold is set off.
DATA_TEXT_RESET_FIELDS = (
    "userEnteredFormat.textFormat.foregroundColor,"
    "userEnteredFormat.textFormat.foregroundColorStyle,"
    "userEnteredFormat.textFormat.bold"
)

TAB_COLORS = {
    schema.TRANSACTIONS: "#2F6FB3",
    schema.BUDGET: "#2E8B57",
    schema.SUBSCRIPTIONS: "#7E57C2",
    schema.RESEARCH: "#E0A100",
    schema.BILLS: "#C2185B",
    schema.PAYSTUBS: "#00897B",
    schema.HOLDINGS: "#3949AB",
    schema.INVESTMENTS: "#5C6BC0",
    schema.NET_WORTH: "#1F3A5F",
    schema.BALANCES: "#8A94A6",
    schema.CATEGORIES: "#8A94A6",
    schema.RULES: "#8A94A6",
    schema.ACCOUNTS: "#8A94A6",
    schema.IMPORTS: "#8A94A6",
    schema.PROFILES: "#8A94A6",
}

MONEY = "$#,##0.00;[Red]-$#,##0.00"
MONEY_WHOLE = "$#,##0"
MONEY_COLUMNS = {
    "amount",
    "balance",
    "typical_amount",
    "latest_amount",
    "yearly_cost",
    "min_amount",
    "max_amount",
    "amount_due",
    "gross",
    "taxes",
    "deductions",
    "net",
    "ytd_gross",
    "ytd_net",
    "price",
    "value",
    "cost_basis",
    "gain",
}
MONEY_WHOLE_COLUMNS = {
    "cash",
    "investments",
    "retirement",
    "property",
    "debts",
    "net_worth",
    "change",
    "monthly_target",
    "this_month",
    "last_month",
    "avg_12_months",
    "suggested_target",
    "remaining_this_month",
    "national_avg_monthly",
}
DATE_COLUMNS = {"date", "balance_date", "first_charge", "last_charge", "next_expected", "bill_date", "due_date"}
DATE_COLUMNS |= {"paid_on", "pay_date", "deposited_on", "period_start", "period_end", "as_of"}
DATETIME_COLUMNS = {"imported_at", "updated_at", "searched_at"}
PERCENT_COLUMNS = {"your_share", "national_share"}
CENTER_COLUMNS = {"status", "cadence", "match_type", "kind", "negate", "last4", "transactions", "charges", "decision"}
CENTER_COLUMNS |= {"symbol", "action", "flow", "source"}
QUANTITY_COLUMNS = {"quantity"}
WRAP_COLUMNS = {"reason", "notes", "flags", "details"}

WIDTHS = {
    "payee": 230,
    "payee_raw": 260,
    "memo": 260,
    "category": 170,
    "subcategory": 200,
    "suggested_category": 170,
    "suggested_subcategory": 200,
    "account": 220,
    "provider": 200,
    "employer": 200,
    "details": 320,
    "notes": 220,
    "reason": 340,
    "sources": 240,
    "source_file": 110,
    "file_name": 220,
    "message": 300,
    "flags": 200,
    "pattern": 220,
    "columns": 220,
    "name": 180,
    "institution": 150,
    "status": 120,
    "date": 100,
    "month": 80,
    "id": 90,
    "key": 160,
    "symbol": 80,
    "security": 240,
    "description": 260,
    "asset_class": 150,
    "security_type": 100,
    "action": 110,
    "flow": 100,
    "estimated": 240,
    "new_accounts": 240,
}
DEFAULT_WIDTH = 115

# Columns you edit get a light fill, so it's clear where to type.
INPUT_COLUMNS = {
    schema.TRANSACTIONS: ["category", "subcategory", "status", "notes"],
    schema.BUDGET: ["monthly_target"],
    schema.SUBSCRIPTIONS: ["decision", "notes"],
    schema.RESEARCH: ["suggested_category", "suggested_subcategory", "decision"],
    schema.ACCOUNTS: ["account", "type", "balance", "balance_date"],
    schema.HOLDINGS: ["asset_class"],
    schema.INVESTMENTS: ["notes"],
    schema.BILLS: ["notes"],
    schema.PAYSTUBS: ["notes"],
    schema.PROFILES: ["account", "negate"],
}

# Columns that only the worker uses, hidden to keep the tabs readable (unhide any time).
HIDDEN = {
    schema.TRANSACTIONS: ["id", "ai_category", "rule_id"],
    schema.SUBSCRIPTIONS: ["key"],
    schema.RESEARCH: ["key"],
    schema.ACCOUNTS: ["key"],
    schema.BILLS: ["transaction_id", "key"],
    schema.PAYSTUBS: ["transaction_id", "key"],
    schema.IMPORTS: ["file_id", "md5"],
    schema.HOLDINGS: ["account_key", "key"],
    schema.INVESTMENTS: ["transaction_id", "id"],
    schema.BALANCES: ["account_key", "key"],
}

STATUS_VALUES = ["auto", "needs review", "reviewed"]
ASSET_CLASSES = ["US stocks", "International stocks", "Bonds", "Cash", "Target date", "Real estate", "Other"]
DROPDOWNS: dict[str, dict[str, list[str] | str]] = {
    schema.TRANSACTIONS: {"category": "categories", "subcategory": "subcategories", "status": STATUS_VALUES},
    schema.SUBSCRIPTIONS: {"decision": ["keep", "cancel", "review", "cancelled"]},
    schema.RESEARCH: {
        "decision": ["accept", "reject"],
        "suggested_category": "categories",
        "suggested_subcategory": "subcategories",
    },
    schema.RULES: {
        "match_type": ["exact", "starts with", "contains", "regex"],
        "category": "categories",
        "subcategory": "subcategories",
        "created_by": ["you", "research", "correction", "bill", "pay stub"],
    },
    schema.CATEGORIES: {"kind": ["expense", "income", "transfer"]},
    schema.PROFILES: {"negate": ["TRUE", "FALSE"]},
    schema.ACCOUNTS: {"type": schema.ACCOUNT_TYPES},
    schema.HOLDINGS: {"asset_class": ASSET_CLASSES},
    schema.INVESTMENTS: {"flow": FLOWS},
}

# Read-only in the Sheet: every header row, and the columns the worker fills in. Warning-only protection: anyone
# who edits them (a sort that takes in the header row, a typed-over amount) is asked to confirm first, while the
# worker's API writes and every column meant for people work as before. Tabs that are yours throughout only get
# their header row protected. Columns you add yourself are never protected.
PROTECT_NOTE = "Budget Robot: filled in by the worker. Edit the yellow columns instead."
HEADER_ONLY_TABS = {schema.CATEGORIES, schema.RULES}


def protected_columns(tab: str, headers: list[str]) -> list[tuple[int, int]]:
    """Runs of columns (start, end exclusive) below the header that the worker owns."""
    if tab in HEADER_ONLY_TABS or tab not in schema.TABS:
        return []
    owned = set(schema.TABS[tab]) - set(INPUT_COLUMNS.get(tab, []))
    runs: list[tuple[int, int]] = []
    for j, h in enumerate(headers):
        if h in owned:
            if runs and runs[-1][1] == j:
                runs[-1] = (runs[-1][0], j + 1)
            else:
                runs.append((j, j + 1))
    return runs


def _protect(rng: dict[str, int]) -> Request:
    return {"addProtectedRange": {"protectedRange": {"range": rng, "description": PROTECT_NOTE, "warningOnly": True}}}


FILTERED_TABS = {
    schema.TRANSACTIONS,
    schema.SUBSCRIPTIONS,
    schema.BILLS,
    schema.PAYSTUBS,
    schema.RESEARCH,
    schema.RULES,
    schema.HOLDINGS,
    schema.INVESTMENTS,
}


def _col_range(sheet_id: int, j: int, start_row: int = 1) -> dict[str, int]:
    return {"sheetId": sheet_id, "startRowIndex": start_row, "startColumnIndex": j, "endColumnIndex": j + 1}


def _list_source(kind: str) -> dict[str, Any]:
    letter = "A" if kind == "categories" else "B"
    return {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": f"='{schema.CATEGORIES}'!${letter}$2:${letter}"}]}


def _rule_for_row(sheet_id: int, ncols: int, formula: str, bg: str) -> Request:
    return {
        "addConditionalFormatRule": {
            "index": 0,
            "rule": {
                "ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": ncols}],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": formula}]},
                    "format": {"backgroundColor": rgb(bg)},
                },
            },
        }
    }


def _rule_for_column(sheet_id: int, j: int, condition: dict[str, Any], fmt: dict[str, Any]) -> Request:
    return {
        "addConditionalFormatRule": {
            "index": 0,
            "rule": {"ranges": [_col_range(sheet_id, j)], "booleanRule": {"condition": condition, "format": fmt}},
        }
    }


def format_requests(
    tab: str,
    headers: list[str],
    sheet_id: int,
    *,
    old_rules: int = 0,
    old_bandings: list[int] | None = None,
    old_protections: list[int] | None = None,
) -> list[Request]:
    """Every request to style one tab, starting by removing the banding and highlights it put there before."""
    n = len(headers)
    col = {h: j for j, h in enumerate(headers)}
    reqs: list[Request] = []

    # Start clean: the previous banding and conditional formats on this tab.
    for band_id in old_bandings or []:
        reqs.append({"deleteBanding": {"bandedRangeId": band_id}})
    for _ in range(old_rules):
        reqs.append({"deleteConditionalFormatRule": {"sheetId": sheet_id, "index": 0}})
    for protection_id in old_protections or []:
        reqs.append({"deleteProtectedRange": {"protectedRangeId": protection_id}})

    # Tab color, frozen header.
    props: dict[str, Any] = {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}}
    fields = "gridProperties.frozenRowCount"
    if tab in TAB_COLORS:
        props["tabColorStyle"] = {"rgbColor": rgb(TAB_COLORS[tab])}
        fields += ",tabColorStyle"
    if tab in (schema.TRANSACTIONS, schema.BUDGET):
        props["gridProperties"]["frozenColumnCount"] = 1 if tab == schema.BUDGET else 0
        fields += ",gridProperties.frozenColumnCount"
    reqs.append({"updateSheetProperties": {"properties": props, "fields": fields}})

    # Header row.
    reqs.append(
        {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": n,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": rgb(HEADER_BG),
                        "textFormat": {"bold": True, "foregroundColor": rgb(HEADER_FG)},
                        "verticalAlignment": "MIDDLE",
                        "wrapStrategy": "WRAP",
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,wrapStrategy)",
            }
        }
    )
    reqs.append(
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                "properties": {"pixelSize": 34},
                "fields": "pixelSize",
            }
        }
    )

    # Data rows: plain dark text. Rows once written under the header (by values.append, before #4) copied its bold
    # white font, which was unreadable on the white and light-blue bands. Resetting it here repairs those rows and
    # any that inherit it later; the per-column formats below then add muted grey where it's meant.
    reqs.append(
        {
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": n},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": False}}},
                "fields": DATA_TEXT_RESET_FIELDS,
            }
        }
    )

    # Alternating row colors.
    reqs.append(
        {
            "addBanding": {
                "bandedRange": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": n},
                    "rowProperties": {
                        "headerColor": rgb(HEADER_BG),
                        "firstBandColor": rgb("#FFFFFF"),
                        "secondBandColor": rgb(BAND_LIGHT),
                    },
                }
            }
        }
    )

    # Per column: width, number format, alignment, wrapping, input fill.
    inputs = set(INPUT_COLUMNS.get(tab, []))
    for h, j in col.items():
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": j, "endIndex": j + 1},
                    "properties": {"pixelSize": WIDTHS.get(h, DEFAULT_WIDTH), "hiddenByUser": h in HIDDEN.get(tab, [])},
                    "fields": "pixelSize,hiddenByUser",
                }
            }
        )
        fmt: dict[str, Any] = {}
        if h in MONEY_COLUMNS:
            fmt["numberFormat"] = {"type": "CURRENCY", "pattern": MONEY}
        elif h in MONEY_WHOLE_COLUMNS:
            fmt["numberFormat"] = {"type": "CURRENCY", "pattern": MONEY_WHOLE}
        elif h == "month" and tab == schema.NET_WORTH:
            fmt["numberFormat"] = {"type": "DATE", "pattern": "mmm yyyy"}
        elif h in QUANTITY_COLUMNS:
            fmt["numberFormat"] = {"type": "NUMBER", "pattern": "#,##0.####"}
        elif h in DATE_COLUMNS:
            fmt["numberFormat"] = {"type": "DATE", "pattern": "yyyy-mm-dd"}
        elif h in DATETIME_COLUMNS:
            fmt["numberFormat"] = {"type": "DATE_TIME", "pattern": "yyyy-mm-dd hh:mm"}
        elif h in PERCENT_COLUMNS:
            fmt["numberFormat"] = {"type": "PERCENT", "pattern": "0.0%"}
        elif h == "confidence" and tab == schema.RESEARCH:
            fmt["numberFormat"] = {"type": "PERCENT", "pattern": "0%"}
        elif h in ("month", "last4", "key", "id", "transfer_id", "fingerprint"):
            fmt["numberFormat"] = {"type": "TEXT"}
        if h in CENTER_COLUMNS:
            fmt["horizontalAlignment"] = "CENTER"
        fmt["wrapStrategy"] = "WRAP" if h in WRAP_COLUMNS else "CLIP"
        if h in ("payee_raw", "memo", "source_file", "sources", "key", "id", "md5", "file_id", "imported_at"):
            fmt["textFormat"] = {"foregroundColor": rgb(MUTED)}
        if h in inputs:
            fmt["backgroundColor"] = rgb(INPUT_BG)
        reqs.append(
            {
                "repeatCell": {
                    "range": _col_range(sheet_id, j),
                    "cell": {"userEnteredFormat": fmt},
                    "fields": "userEnteredFormat(" + ",".join(sorted(fmt)) + ")",
                }
            }
        )

    # Dropdowns. Not strict: a value that isn't in the list is flagged, not refused.
    for h, source in DROPDOWNS.get(tab, {}).items():
        if h not in col:
            continue
        if isinstance(source, str):
            condition = _list_source(source)
        else:
            condition = {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in source]}
        reqs.append(
            {
                "setDataValidation": {
                    "range": _col_range(sheet_id, col[h]),
                    "rule": {"condition": condition, "showCustomUi": True, "strict": False},
                }
            }
        )

    # Highlights.
    reqs.extend(_highlights(tab, col, sheet_id, n))

    # Read-only parts.
    reqs.append(
        _protect(
            {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": n}
        )
    )
    for start, end in protected_columns(tab, headers):
        reqs.append(
            _protect({"sheetId": sheet_id, "startRowIndex": 1, "startColumnIndex": start, "endColumnIndex": end})
        )

    if tab in FILTERED_TABS:
        reqs.append(
            {
                "setBasicFilter": {
                    "filter": {
                        "range": {"sheetId": sheet_id, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": n}
                    }
                }
            }
        )
    return reqs


def _letter(col: dict[str, int], h: str) -> str:
    return schema.col_letter(col[h])


def _highlights(tab: str, col: dict[str, int], sheet_id: int, n: int) -> list[Request]:
    reqs: list[Request] = []
    green = {"textFormat": {"foregroundColor": rgb(GREEN)}}
    if tab == schema.TRANSACTIONS:
        if "status" in col:
            reqs.append(_rule_for_row(sheet_id, n, f'=${_letter(col, "status")}2="needs review"', REVIEW_BG))
        if "amount" in col:
            reqs.append(
                _rule_for_column(
                    sheet_id, col["amount"], {"type": "NUMBER_GREATER", "values": [{"userEnteredValue": "0"}]}, green
                )
            )
        if "transfer_id" in col:
            reqs.append(_rule_for_row(sheet_id, n, f'=${_letter(col, "transfer_id")}2<>""', "#EEF0F3"))
    elif tab == schema.BUDGET and "remaining_this_month" in col:
        j = col["remaining_this_month"]
        reqs.append(
            _rule_for_column(
                sheet_id,
                j,
                {"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]},
                {"backgroundColor": rgb(BAD_BG), "textFormat": {"foregroundColor": rgb(RED), "bold": True}},
            )
        )
        reqs.append(
            _rule_for_column(
                sheet_id,
                j,
                {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "0"}]},
                {"backgroundColor": rgb(GOOD_BG), "textFormat": {"foregroundColor": rgb(GREEN)}},
            )
        )
        if "this_month" in col and "monthly_target" in col:
            t, m = _letter(col, "this_month"), _letter(col, "monthly_target")
            reqs.append(
                _rule_for_column(
                    sheet_id,
                    col["this_month"],
                    {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=AND(${m}2<>"",${t}2>${m}2)'}]},
                    {"textFormat": {"foregroundColor": rgb(RED), "bold": True}},
                )
            )
    elif tab == schema.SUBSCRIPTIONS:
        if "flags" in col:
            reqs.append(_rule_for_row(sheet_id, n, f'=${_letter(col, "flags")}2<>""', REVIEW_BG))
        if "decision" in col:
            d = _letter(col, "decision")
            reqs.append(_rule_for_row(sheet_id, n, f'=OR(${d}2="cancel",${d}2="cancelled")', BAD_BG))
        if "status" in col:
            s = _letter(col, "status")
            reqs.append(_rule_for_row(sheet_id, n, f'=OR(${s}2="missed",${s}2="no longer seen")', "#EEF0F3"))
    elif tab in (schema.BILLS, schema.PAYSTUBS) and "status" in col:
        s = _letter(col, "status")
        reqs.append(_rule_for_row(sheet_id, n, f'=OR(${s}2="paid",${s}2="deposited")', GOOD_BG))
        if tab == schema.BILLS and "due_date" in col:
            d = _letter(col, "due_date")
            reqs.append(_rule_for_row(sheet_id, n, f'=AND(${s}2="unpaid",${d}2<>"",${d}2<TODAY())', BAD_BG))
    elif tab in (schema.HOLDINGS, schema.NET_WORTH, schema.INVESTMENTS):
        red = {"textFormat": {"foregroundColor": rgb(RED)}}
        for h in ("gain", "change", "amount"):
            if h in col:
                reqs.append(
                    _rule_for_column(
                        sheet_id, col[h], {"type": "NUMBER_GREATER", "values": [{"userEnteredValue": "0"}]}, green
                    )
                )
                reqs.append(
                    _rule_for_column(
                        sheet_id, col[h], {"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]}, red
                    )
                )
        if tab == schema.NET_WORTH and "net_worth" in col:
            reqs.append(
                _rule_for_column(
                    sheet_id,
                    col["net_worth"],
                    {"type": "NOT_BLANK"},
                    {"textFormat": {"bold": True}, "backgroundColor": rgb(GOOD_BG)},
                )
            )
        if tab == schema.INVESTMENTS and "flow" in col:
            reqs.append(_rule_for_row(sheet_id, n, f'=${_letter(col, "flow")}2="trade"', "#F7F8FA"))
    elif tab == schema.RESEARCH and "status" in col:
        s = _letter(col, "status")
        reqs.append(_rule_for_row(sheet_id, n, f'=${s}2="applied"', GOOD_BG))
        reqs.append(_rule_for_row(sheet_id, n, f'=${s}2="rejected"', "#EEF0F3"))
        reqs.append(_rule_for_row(sheet_id, n, f'=${s}2="waiting for you"', REVIEW_BG))
    return reqs
