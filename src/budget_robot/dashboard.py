"""The Dashboard tab: headline numbers, charts and short tables, built from the other tabs.

Spending, income and investment cash flow are formulas over Transactions and Investment activity, so they follow
your category changes at once. Net worth, accounts and asset classes are written as values each time the worker
rebuilds the tab (at start and after each import), because they come from statements.

Formulas find their columns from each tab's header row, so reordered or added columns keep working. The tab is the
worker's: it's cleared and rebuilt each time, so keep your own notes on a tab of your own.

`build` returns plain data (cells, styles, merges, charts); `requests` turns it into Sheets API requests.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from budget_robot import investments as inv
from budget_robot import schema
from budget_robot.sheet_format import BAND_LIGHT, HEADER_BG, HEADER_FG, MUTED, rgb

# Palette: the app's navy for text and headers; chart series in a fixed, colour-blind-checked order.
NAVY = "#1F3A5F"
TILE_BG = "#F4F7FB"
RULE = "#D5DCE6"
SERIES = ["#257DE0", "#F47230", "#00B894"]
REFERENCE = "#B8C4D6"  # a target or other reference value next to a series

# The tabs whose columns the formulas reference (plus Net worth, which a chart reads).
FORMULA_TABS = [
    schema.TRANSACTIONS,
    schema.CATEGORIES,
    schema.BUDGET,
    schema.INVESTMENTS,
    schema.BILLS,
    schema.SUBSCRIPTIONS,
    schema.RESEARCH,
    schema.PAYSTUBS,
    schema.NET_WORTH,
]
PROTECT_NOTE = "Budget Robot: the Dashboard is rebuilt after each import, so edits here don't last."
MONEY = "$#,##0;[Red]-$#,##0"
PERCENT = "0%"
MONTH = "mmm yyyy"
DATE = "yyyy-mm-dd"

COLS = 13  # A is a narrow gutter; content runs B..M
GUTTER_PX = 24
COL_PX = 108
ROW_PX = 21
CHART_ROWS = 15
CHART_H = CHART_ROWS * ROW_PX
CHART_W = 6 * COL_PX - 12
LEFT, RIGHT = 1, 7  # first column of each half (B and H)
MONTHS = 12


@dataclass
class Chart:
    kind: str  # BAR (horizontal), COLUMN or LINE
    title: str
    tab: str  # the tab its data is on
    domain: tuple[int, int, int]  # column, first row, last row (0-based, header row included)
    series: list[tuple[int, str]]  # (column, color)
    anchor: tuple[int, int]  # row, column on the Dashboard (0-based)
    legend: bool = True
    stacked: bool = False


@dataclass
class Style:
    r0: int
    r1: int  # exclusive
    c0: int
    c1: int  # exclusive
    fmt: dict[str, Any]


@dataclass
class Dashboard:
    cells: list[list[Any]]
    styles: list[Style] = field(default_factory=list)
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)  # r0, r1, c0, c1 (exclusive ends)
    borders: list[tuple[int, int, int, int, str, str]] = field(default_factory=list)  # ..., side, color
    bands: list[tuple[int, int, int, int]] = field(default_factory=list)
    charts: list[Chart] = field(default_factory=list)
    row_heights: dict[int, int] = field(default_factory=dict)


@dataclass
class Inputs:
    """What the Dashboard is built from, read from the Sheet by `Book.write_dashboard`."""

    now: dt.datetime
    headers: dict[str, list[str]]  # tab -> column keys, as the header row reads now
    budget_rows: int  # categories in the Budget tab
    net_worth: list[dict[str, str]]  # Net worth rows (values as read)
    accounts: list[dict[str, str]]  # Accounts rows
    holdings: list[dict[str, str]]  # Holdings rows
    has_holdings: set[str] = field(default_factory=set)  # account keys with holdings or activity


def _q(tab: str) -> str:
    return "'" + tab.replace("'", "''") + "'"


def _col(inputs: Inputs, tab: str, key: str) -> str | None:
    """An open range for a column, like 'Transactions'!$F$2:$F, or None if the tab doesn't have it."""
    keys = inputs.headers.get(tab, [])
    if key not in keys:
        return None
    letter = schema.col_letter(keys.index(key))
    return f"{_q(tab)}!${letter}$2:${letter}"


def _a1(row: int, col: int) -> str:
    """0-based row and column -> A1."""
    return f"{schema.col_letter(col)}{row + 1}"


def _num(value: str) -> Decimal:
    try:
        return Decimal(str(value).replace("$", "").replace(",", "")) if str(value).strip() else Decimal(0)
    except Exception:
        return Decimal(0)


class _Builder:
    def __init__(self, inputs: Inputs) -> None:
        from budget_robot.sheet import Formula

        self.F = Formula
        self.inputs = inputs
        self.d = Dashboard(cells=[])

    # -- grid helpers

    def put(self, row: int, col: int, value: Any) -> None:
        cells = self.d.cells
        while len(cells) <= row:
            cells.append([])
        while len(cells[row]) <= col:
            cells[row].append("")
        cells[row][col] = value

    def style(self, r0: int, r1: int, c0: int, c1: int, **fmt: Any) -> None:
        self.d.styles.append(Style(r0, r1, c0, c1, fmt))

    def merge(self, row: int, c0: int, c1: int, rows: int = 1) -> None:
        if c1 - c0 > 1 or rows > 1:
            self.d.merges.append((row, row + rows, c0, c1))

    def section(self, row: int, col: int, title: str, note: str = "") -> None:
        self.put(row, col, title)
        self.merge(row, col, col + 6)
        self.style(row, row + 1, col, col + 6, textFormat={"bold": True, "fontSize": 13, "foregroundColor": NAVY})
        self.d.borders.append((row, row + 1, col, col + 6, "bottom", RULE))
        if note:
            self.put(row + 1, col, note)
            self.merge(row + 1, col, col + 6)
            self.style(row + 1, row + 2, col, col + 6, textFormat={"fontSize": 9, "foregroundColor": MUTED})

    def table_header(self, row: int, col: int, labels: list[str]) -> None:
        for j, text in enumerate(labels):
            self.put(row, col + j, text)
        self.style(
            row,
            row + 1,
            col,
            col + len(labels),
            backgroundColor=HEADER_BG,
            textFormat={"bold": True, "foregroundColor": HEADER_FG},
            horizontalAlignment="CENTER",
        )

    def tile(self, row: int, col: int, label: str, value: Any, sub: Any, fmt: str = MONEY) -> None:
        self.put(row, col, label)
        self.put(row + 1, col, value)
        self.put(row + 2, col, sub)
        for r in range(row, row + 3):
            self.merge(r, col, col + 3)
        self.style(row, row + 3, col, col + 3, backgroundColor=TILE_BG, horizontalAlignment="LEFT")
        self.style(row, row + 1, col, col + 3, textFormat={"bold": True, "fontSize": 9, "foregroundColor": MUTED})
        self.style(
            row + 1,
            row + 2,
            col,
            col + 3,
            textFormat={"bold": True, "fontSize": 20, "foregroundColor": NAVY},
            numberFormat={"type": "NUMBER", "pattern": fmt},
            verticalAlignment="MIDDLE",
        )
        self.style(row + 2, row + 3, col, col + 3, textFormat={"fontSize": 9, "foregroundColor": MUTED})
        self.d.borders.append((row, row + 3, col, col + 1, "left", SERIES[0]))
        self.d.row_heights[row + 1] = 38

    # -- the page

    def build(self) -> Dashboard:
        i = self.inputs
        self.put(0, LEFT, "Household dashboard")
        self.merge(0, LEFT, COLS)
        self.style(0, 1, LEFT, COLS, textFormat={"bold": True, "fontSize": 22, "foregroundColor": NAVY})
        self.d.row_heights[0] = 44
        self.put(
            1,
            LEFT,
            f"Updated {i.now:%Y-%m-%d %H:%M}. Spending and income follow your categories as you change them; net "
            "worth and investments are from your latest statements.",
        )
        self.merge(1, LEFT, COLS)
        self.style(1, 2, LEFT, COLS, textFormat={"fontSize": 9, "foregroundColor": MUTED})

        months_row = 29  # first data row of the monthly table (0-based 29 = row 30)
        last_month_row = months_row + MONTHS - 1
        self._tiles(months_row, last_month_row)

        self.section(11, LEFT, "Spending this month", "Categories with spending or a target, largest first")
        self.section(
            11,
            RIGHT,
            "Income and spending by month",
            "Income = income categories. Spending matches the Budget tab: refunds net out, transfers aren't counted",
        )
        n = self._spending_table(28)
        self._monthly_table(28)
        self.d.charts.append(
            Chart(
                "BAR",
                "Spent this month vs target",
                schema.DASHBOARD,
                (LEFT, 28, 29 + n),
                [(LEFT + 1, SERIES[0]), (LEFT + 2, REFERENCE)],
                (13, LEFT),
            )
        )
        self.d.charts.append(
            Chart(
                "COLUMN",
                "Income and spending",
                schema.DASHBOARD,
                (RIGHT, 28, 29 + MONTHS),
                [(RIGHT + 1, SERIES[0]), (RIGHT + 2, SERIES[1])],
                (13, RIGHT),
            )
        )

        s2 = max(29 + n, 29 + MONTHS + 1) + 2
        self._net_worth_and_investments(s2)
        return self.d

    def _tiles(self, first: int, last: int) -> None:
        i = self.inputs
        nw = i.net_worth[-1] if i.net_worth else {}
        prev = i.net_worth[-2] if len(i.net_worth) > 1 else {}
        net = _num(nw.get("net_worth", ""))
        if nw:
            change: Decimal | None = None
            if (nw.get("change") or "").strip():
                change = _num(nw.get("change", ""))  # leaves out accounts counted for the first time
            elif prev:
                change = net - _num(prev.get("net_worth", ""))
            sub_nw = (
                f"{'Up' if change >= 0 else 'Down'} ${abs(change):,.0f} since last month" if change is not None else ""
            )
            if (nw.get("new_accounts") or "").strip():
                sub_nw += " (new accounts not counted as a gain)"
        else:
            sub_nw = "Appears once statements with balances are in"
        homes = _num(nw.get("property", ""))
        if homes:
            sub_nw = f"{sub_nw}; ${homes:,.0f} of it property" if sub_nw else f"${homes:,.0f} of it property"
        invest = _num(nw.get("investments", "")) + _num(nw.get("retirement", ""))
        retire = _num(nw.get("retirement", ""))
        row = 3
        self.tile(row, 1, "NET WORTH", net if nw else "", sub_nw)
        self.tile(row, 4, "CASH", _num(nw.get("cash", "")) if nw else "", "Checking, savings and the like")
        self.tile(
            row, 7, "INVESTMENTS", invest if nw else "", f"Including ${retire:,.0f} for retirement" if retire else ""
        )
        self.tile(row, 10, "DEBTS", _num(nw.get("debts", "")) if nw else "", "Cards, loans and mortgage")

        target = _col(i, schema.BUDGET, "monthly_target")
        budget = f"SUM({target})" if target else "0"
        spent, income, saved = f"$J${last + 1}", f"$I${last + 1}", (f"$K${first + 1}:$K${last + 1}")
        row = 7
        self.tile(row, 1, "SPENT THIS MONTH", self.F(f"={spent}"), self.F(f'="Budget "&TEXT({budget},"$#,##0")'))
        self.tile(
            row,
            4,
            "LEFT TO SPEND",
            self.F(f'=IF({budget}=0,"Set targets",{budget}-{spent})'),
            "This month, across your Budget targets",
        )
        self.tile(
            row,
            7,
            "INCOME THIS MONTH",
            self.F(f"={income}"),
            self.F(f'="Last month "&TEXT($I${last},"$#,##0")'),
        )
        self.tile(
            row,
            10,
            "SAVINGS RATE",
            self.F(f'=IFERROR(SUM({saved})/SUM($I${first + 1}:$I${last + 1}),"")'),
            "Share of income kept, last 12 months",
            fmt=PERCENT,
        )

    def _spending_table(self, row: int) -> int:
        i = self.inputs
        b = {k: _col(i, schema.BUDGET, k) for k in ("category", "this_month", "monthly_target", "remaining_this_month")}
        b["avg"] = _col(i, schema.BUDGET, "avg_12_months")
        self.table_header(row, LEFT, ["Category", "This month", "Target", "Left", "12-month avg"])
        n = max(i.budget_rows, 1)
        if all(b.values()):
            cat, this, tgt, left, avg = (
                b["category"],
                b["this_month"],
                b["monthly_target"],
                b["remaining_this_month"],
                b["avg"],
            )
            self.put(
                row + 1,
                LEFT,
                self.F(
                    f'=IFERROR(SORT(FILTER({{{cat},{this},{tgt},{left},{avg}}},{cat}<>"",({this}>0)+({tgt}>0)),2,FALSE),'
                    '"No spending yet this month")'
                ),
            )
        else:
            self.put(row + 1, LEFT, "The Budget tab is missing a column this table needs.")
        self.style(row + 1, row + 1 + n, LEFT + 1, LEFT + 5, numberFormat={"type": "NUMBER", "pattern": MONEY})
        self.d.bands.append((row, row + 1 + n, LEFT, LEFT + 5))
        return n

    def _flow_terms(self) -> tuple[str, str, str] | None:
        """SUMPRODUCT terms for one month's income and spending, the same way the Budget tab counts.

        Income is money in under an income-kind category. Spending is everything else that isn't a transfer, netted,
        so a refund lowers that category's spending instead of counting as income; money out with no category yet
        counts as spending (the Budget tab's Uncategorized row), money in with no category isn't counted until it has
        one (it's usually a card payment or a move between accounts).
        """
        i = self.inputs
        amt, date, cat = (_col(i, schema.TRANSACTIONS, k) for k in ("amount", "date", "category"))
        ccat, kind = _col(i, schema.CATEGORIES, "category"), _col(i, schema.CATEGORIES, "kind")
        if not (amt and date and cat and ccat and kind):
            return None

        def is_kind(k: str) -> str:
            return f'(COUNTIFS({ccat},{cat},{kind},"{k}")>0)'

        when = f"({date}>=$H{{r}})*({date}<EDATE($H{{r}},1))"
        income = f"{when}*{is_kind('income')}*{amt}"
        spending = f'{when}*(({cat}<>"")*(1-{is_kind("income")})*(1-{is_kind("transfer")})+({cat}="")*({amt}<0))*{amt}'
        return amt, income, spending

    def _monthly_table(self, row: int) -> None:
        self.table_header(row, RIGHT, ["Month", "Income", "Spending", "Saved", "Saved %"])
        terms = self._flow_terms()
        for k in range(MONTHS):
            r = row + 1 + k
            a1 = r + 1
            self.put(r, RIGHT, self.F(f"=EDATE(EOMONTH(TODAY(),-1)+1,{k - (MONTHS - 1)})"))
            if terms is None:
                continue
            _, income, spending = (t.replace("{r}", str(a1)) for t in terms)
            self.put(r, RIGHT + 1, self.F(f"=ARRAYFORMULA(SUMPRODUCT({income}))"))
            self.put(r, RIGHT + 2, self.F(f"=ARRAYFORMULA(-SUMPRODUCT({spending}))"))
            self.put(r, RIGHT + 3, self.F(f"=I{a1}-J{a1}"))
            self.put(r, RIGHT + 4, self.F(f'=IF(I{a1}>0,K{a1}/I{a1},"")'))
        total = row + 1 + MONTHS
        first, last = row + 2, row + 1 + MONTHS
        self.put(total, RIGHT, "Last 12 months")
        for j, letter in enumerate("IJK", start=1):
            self.put(total, RIGHT + j, self.F(f"=SUM({letter}{first}:{letter}{last})"))
        self.put(total, RIGHT + 4, self.F(f'=IF(I{total + 1}>0,K{total + 1}/I{total + 1},"")'))
        self.style(row + 1, total, RIGHT, RIGHT + 1, numberFormat={"type": "DATE", "pattern": MONTH})
        self.style(row + 1, total + 1, RIGHT + 1, RIGHT + 4, numberFormat={"type": "NUMBER", "pattern": MONEY})
        self.style(row + 1, total + 1, RIGHT + 4, RIGHT + 5, numberFormat={"type": "PERCENT", "pattern": PERCENT})
        self.style(total, total + 1, RIGHT, RIGHT + 5, textFormat={"bold": True})
        self.d.borders.append((total, total + 1, RIGHT, RIGHT + 5, "top", NAVY))
        self.d.bands.append((row, total, RIGHT, RIGHT + 5))

    def _net_worth_and_investments(self, s2: int) -> None:
        i = self.inputs
        self.section(s2, LEFT, "Net worth over time", "Month-end balances; estimated months are worked back")
        self.section(s2, RIGHT, "Investments by asset class", "From the Holdings tab; change asset classes there")
        nw_keys = i.headers.get(schema.NET_WORTH, [])
        if i.net_worth and "month" in nw_keys and "net_worth" in nw_keys:
            self.d.charts.append(
                Chart(
                    "LINE",
                    "Net worth",
                    schema.NET_WORTH,
                    (nw_keys.index("month"), 0, len(i.net_worth) + 1),
                    [(nw_keys.index("net_worth"), SERIES[0])],
                    (s2 + 2, LEFT),
                    legend=False,
                )
            )
        else:
            self.put(s2 + 3, LEFT, "No balances yet. Net worth appears once statements with balances are imported.")
            self.merge(s2 + 3, LEFT, LEFT + 6)
            self.style(s2 + 3, s2 + 4, LEFT, LEFT + 6, textFormat={"italic": True, "foregroundColor": MUTED})

        t = s2 + 2 + CHART_ROWS + 1
        n_accounts = self._accounts_table(t)
        n_classes = self._allocation_table(t)
        if n_classes:
            self.d.charts.append(
                Chart(
                    "BAR",
                    "Value by asset class",
                    schema.DASHBOARD,
                    (RIGHT, t, t + n_classes + 1),
                    [(RIGHT + 2, SERIES[0])],
                    (s2 + 2, RIGHT),
                    legend=False,
                )
            )
        else:
            self.put(s2 + 3, RIGHT, "No holdings yet. Drop investment statements (OFX, QFX, CSV or PDF) in New/.")
            self.merge(s2 + 3, RIGHT, RIGHT + 6)
            self.style(s2 + 3, s2 + 4, RIGHT, RIGHT + 6, textFormat={"italic": True, "foregroundColor": MUTED})

        s3 = t + max(n_accounts, n_classes) + 3
        self._investment_flows(s3)
        self._attention(s3)

    def _accounts_table(self, row: int) -> int:
        i = self.inputs
        order = [inv.GROUP_CASH, inv.GROUP_INVESTMENTS, inv.GROUP_RETIREMENT, inv.GROUP_PROPERTY, inv.GROUP_DEBTS]
        rows = []
        for a in i.accounts:
            if not str(a.get("balance", "")).strip():
                continue
            group = inv.group_of(a.get("type", ""), a.get("key", "") in i.has_holdings)
            value = _num(a.get("balance", ""))
            if group == inv.GROUP_DEBTS:
                value = -abs(value)
            rows.append((order.index(group), -value, a.get("account", ""), a.get("type", ""), value, a))
        rows.sort(key=lambda x: (x[0], x[1], x[2]))
        self.table_header(row, LEFT, ["Account", "", "Type", "Balance", "As of"])
        self.merge(row, LEFT, LEFT + 2)
        for k, (_g, _v, name, kind, value, a) in enumerate(rows, start=1):
            r = row + k
            self.put(r, LEFT, name)
            self.merge(r, LEFT, LEFT + 2)
            self.put(r, LEFT + 2, kind)
            self.put(r, LEFT + 3, value)
            self.put(r, LEFT + 4, a.get("balance_date", ""))
        total = row + len(rows) + 1
        self.put(total, LEFT, "Total")
        self.merge(total, LEFT, LEFT + 2)
        self.put(total, LEFT + 3, sum((x[4] for x in rows), Decimal(0)))
        self.style(row + 1, total + 1, LEFT + 3, LEFT + 4, numberFormat={"type": "NUMBER", "pattern": MONEY})
        self.style(row + 1, total, LEFT + 4, LEFT + 5, numberFormat={"type": "DATE", "pattern": DATE})
        self.style(total, total + 1, LEFT, LEFT + 5, textFormat={"bold": True})
        self.d.borders.append((total, total + 1, LEFT, LEFT + 5, "top", NAVY))
        self.d.bands.append((row, total, LEFT, LEFT + 5))
        return len(rows) + 1

    def _allocation_table(self, row: int) -> int:
        by_class: dict[str, Decimal] = defaultdict(Decimal)
        for h in self.inputs.holdings:
            by_class[h.get("asset_class", "").strip() or "Other"] += _num(h.get("value", ""))
        classes = sorted(((c, v) for c, v in by_class.items() if v), key=lambda x: -x[1])
        if not classes:
            return 0
        total = sum((v for _, v in classes), Decimal(0))
        self.table_header(row, RIGHT, ["Asset class", "", "Value", "Share"])
        self.merge(row, RIGHT, RIGHT + 2)
        for k, (cls, value) in enumerate(classes, start=1):
            self.put(row + k, RIGHT, cls)
            self.merge(row + k, RIGHT, RIGHT + 2)
            self.put(row + k, RIGHT + 2, value)
            self.put(row + k, RIGHT + 3, float(value / total) if total else "")
        end = row + len(classes) + 1
        self.put(end, RIGHT, "Total")
        self.merge(end, RIGHT, RIGHT + 2)
        self.put(end, RIGHT + 2, total)
        self.style(row + 1, end + 1, RIGHT + 2, RIGHT + 3, numberFormat={"type": "NUMBER", "pattern": MONEY})
        self.style(row + 1, end, RIGHT + 3, RIGHT + 4, numberFormat={"type": "PERCENT", "pattern": "0.0%"})
        self.style(end, end + 1, RIGHT, RIGHT + 4, textFormat={"bold": True})
        self.d.borders.append((end, end + 1, RIGHT, RIGHT + 4, "top", NAVY))
        self.d.bands.append((row, end, RIGHT, RIGHT + 4))
        return len(classes)

    def _investment_flows(self, s3: int) -> None:
        i = self.inputs
        self.section(s3, LEFT, "Money in and out of investments", "By month: what you added, took out, and earned")
        amt, flow, date = (_col(i, schema.INVESTMENTS, k) for k in ("amount", "flow", "date"))
        t = s3 + 2 + CHART_ROWS + 1
        self.table_header(t, LEFT, ["Month", "Added", "Taken out", "Earned", "Fees"])
        for k in range(MONTHS):
            r = t + 1 + k
            a1 = r + 1
            self.put(r, LEFT, self.F(f"=EDATE(EOMONTH(TODAY(),-1)+1,{k - (MONTHS - 1)})"))
            if not (amt and flow and date):
                continue
            when = f'{date},">="&$B{a1},{date},"<"&EDATE($B{a1},1)'
            for j, (name, sign) in enumerate(
                (("contribution", ""), ("withdrawal", "-"), ("income", ""), ("fee", "-")), start=1
            ):
                self.put(r, LEFT + j, self.F(f'={sign}SUMIFS({amt},{flow},"{name}",{when})'))
        total = t + 1 + MONTHS
        self.put(total, LEFT, "Last 12 months")
        for j, letter in enumerate("CDEF", start=1):
            self.put(total, LEFT + j, self.F(f"=SUM({letter}{t + 2}:{letter}{total})"))
        self.style(t + 1, total, LEFT, LEFT + 1, numberFormat={"type": "DATE", "pattern": MONTH})
        self.style(t + 1, total + 1, LEFT + 1, LEFT + 5, numberFormat={"type": "NUMBER", "pattern": MONEY})
        self.style(total, total + 1, LEFT, LEFT + 5, textFormat={"bold": True})
        self.d.borders.append((total, total + 1, LEFT, LEFT + 5, "top", NAVY))
        self.d.bands.append((t, total, LEFT, LEFT + 5))
        self.d.charts.append(
            Chart(
                "COLUMN",
                "Added, taken out and earned",
                schema.DASHBOARD,
                (LEFT, t, t + 1 + MONTHS),
                [(LEFT + 1, SERIES[0]), (LEFT + 2, SERIES[1]), (LEFT + 3, SERIES[2])],
                (s3 + 2, LEFT),
            )
        )

    def _attention(self, s3: int) -> None:
        i = self.inputs
        self.section(s3, RIGHT, "Needs your attention", "Counts from the other tabs")
        lines: list[tuple[str, str, str]] = []

        def col(tab: str, key: str) -> str | None:
            return _col(i, tab, key)

        if status := col(schema.TRANSACTIONS, "status"):
            lines.append(("Transactions to review", f'=COUNTIF({status},"needs review")', "0"))
        if status := col(schema.RESEARCH, "status"):
            lines.append(("Merchant suggestions waiting", f'=COUNTIF({status},"waiting for you")', "0"))
        status, due, amount = (
            col(schema.BILLS, "status"),
            col(schema.BILLS, "due_date"),
            col(schema.BILLS, "amount_due"),
        )
        if status and amount:
            lines.append(("Unpaid bills", f'=COUNTIF({status},"unpaid")', "0"))
            lines.append(("Unpaid bills, total", f'=SUMIFS({amount},{status},"unpaid")', MONEY))
        if status and due:
            lines.append(("Next bill due", f'=IFERROR(1/(1/MINIFS({due},{status},"unpaid")),"")', DATE))
        yearly, sstatus, decision = (
            col(schema.SUBSCRIPTIONS, "yearly_cost"),
            col(schema.SUBSCRIPTIONS, "status"),
            col(schema.SUBSCRIPTIONS, "decision"),
        )
        if yearly and sstatus and decision:
            lines.append(
                (
                    "Subscriptions, per year",
                    f'=SUMIFS({yearly},{sstatus},"<>no longer seen",{decision},"<>cancelled")',
                    MONEY,
                )
            )
            lines.append(("Subscriptions marked cancel", f'=COUNTIF({decision},"cancel")', "0"))
        if status := col(schema.PAYSTUBS, "status"):
            lines.append(("Pay stubs without a deposit", f'=COUNTIF({status},"not seen yet")', "0"))
        for k, (label, formula, fmt) in enumerate(lines):
            r = s3 + 2 + k
            self.put(r, RIGHT, label)
            self.merge(r, RIGHT, RIGHT + 4)
            self.put(r, RIGHT + 4, self.F(formula))
            self.merge(r, RIGHT + 4, RIGHT + 6)
            kind = "DATE" if fmt == DATE else "NUMBER"
            self.style(
                r,
                r + 1,
                RIGHT + 4,
                RIGHT + 6,
                numberFormat={"type": kind, "pattern": fmt},
                horizontalAlignment="RIGHT",
                textFormat={"bold": True, "foregroundColor": NAVY},
            )
            self.d.borders.append((r, r + 1, RIGHT, RIGHT + 6, "bottom", RULE))


def build(inputs: Inputs) -> Dashboard:
    return _Builder(inputs).build()


# ------------------------------------------------------------------------------------------------ Sheets requests


def _fmt(fmt: dict[str, Any]) -> dict[str, Any]:
    """Style shorthand (hex colors) -> a CellFormat."""
    out: dict[str, Any] = {}
    for k, v in fmt.items():
        if k == "backgroundColor":
            out[k] = rgb(v)
        elif k == "textFormat":
            tf = dict(v)
            if "foregroundColor" in tf:
                tf["foregroundColor"] = rgb(tf["foregroundColor"])
            out[k] = tf
        else:
            out[k] = v
    return out


def _fields(fmt: dict[str, Any]) -> str:
    parts = []
    for k, v in fmt.items():
        if k == "textFormat":
            parts += [f"textFormat.{t}" for t in v]
        else:
            parts.append(k)
    return "userEnteredFormat(" + ",".join(parts) + ")"


def _grid(sheet_id: int, r0: int, r1: int, c0: int, c1: int) -> dict[str, int]:
    return {"sheetId": sheet_id, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}


def _chart(c: Chart, sheet_id: int, sheet_ids: dict[str, int]) -> dict[str, Any]:
    data_id = sheet_ids[c.tab]
    col, r0, r1 = c.domain

    def src(column: int) -> dict[str, Any]:
        return {"sourceRange": {"sources": [_grid(data_id, r0, r1, column, column + 1)]}}

    axis = "BOTTOM_AXIS" if c.kind == "BAR" else "LEFT_AXIS"
    spec: dict[str, Any] = {
        "title": c.title,
        "titleTextFormat": {"bold": True, "fontSize": 12, "foregroundColor": rgb(NAVY)},
        "fontName": "Roboto",
        "backgroundColor": rgb("#FFFFFF"),
        "basicChart": {
            "chartType": c.kind,
            "legendPosition": "BOTTOM_LEGEND" if c.legend else "NO_LEGEND",
            "headerCount": 1,
            "axis": [
                {"position": "BOTTOM_AXIS", "format": {"fontSize": 9, "foregroundColor": rgb(MUTED)}},
                {"position": "LEFT_AXIS", "format": {"fontSize": 9, "foregroundColor": rgb(MUTED)}},
            ],
            "domains": [{"domain": src(col)}],
            "series": [
                {
                    "series": src(scol),
                    "targetAxis": axis,
                    "colorStyle": {"rgbColor": rgb(color)},
                    **({"lineStyle": {"width": 3}} if c.kind == "LINE" else {}),
                }
                for scol, color in c.series
            ],
        },
    }
    if c.stacked:
        spec["basicChart"]["stackedType"] = "STACKED"
    row, column = c.anchor
    return {
        "addChart": {
            "chart": {
                "spec": spec,
                "position": {
                    "overlayPosition": {
                        "anchorCell": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": column},
                        "offsetXPixels": 2,
                        "offsetYPixels": 4,
                        "widthPixels": CHART_W,
                        "heightPixels": CHART_H,
                    }
                },
            }
        }
    }


def requests(
    d: Dashboard,
    sheet_id: int,
    sheet_ids: dict[str, int],
    *,
    old_charts: list[int] | None = None,
    old_bandings: list[int] | None = None,
    old_protections: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Every request to style the Dashboard, starting from a clean tab (old charts, bands, merges and formats)."""
    rows = max(len(d.cells), 1) + 2
    reqs: list[dict[str, Any]] = [{"deleteEmbeddedObject": {"objectId": cid}} for cid in old_charts or []]
    reqs += [{"deleteBanding": {"bandedRangeId": b}} for b in old_bandings or []]
    reqs += [{"deleteProtectedRange": {"protectedRangeId": p}} for p in old_protections or []]
    whole = {"sheetId": sheet_id}
    reqs += [
        {"unmergeCells": {"range": whole}},
        {"repeatCell": {"range": whole, "cell": {}, "fields": "userEnteredFormat"}},
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sheet_id,
                    "index": 0,
                    "hidden": False,
                    "tabColorStyle": {"rgbColor": rgb(NAVY)},
                    "gridProperties": {"hideGridlines": True, "frozenRowCount": 0},
                },
                "fields": "index,hidden,tabColorStyle,gridProperties.hideGridlines,gridProperties.frozenRowCount",
            }
        },
        # The other tabs follow in schema.TAB_ORDER, back-office ones hidden. Placed front to back, each tab only
        # ever moves left.
        *(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": sheet_ids[t], "index": i, "hidden": t in schema.HIDDEN_TABS},
                    "fields": "index,hidden",
                }
            }
            for i, t in enumerate((t for t in schema.TAB_ORDER if t in sheet_ids and sheet_ids[t] != sheet_id), start=1)
        ),
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                "properties": {"pixelSize": GUTTER_PX},
                "fields": "pixelSize",
            }
        },
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 1, "endIndex": COLS},
                "properties": {"pixelSize": COL_PX},
                "fields": "pixelSize",
            }
        },
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": 0, "endIndex": rows},
                "properties": {"pixelSize": ROW_PX},
                "fields": "pixelSize",
            }
        },
        {
            "repeatCell": {
                "range": _grid(sheet_id, 0, rows, 0, COLS),
                "cell": {
                    "userEnteredFormat": {
                        "textFormat": {"fontFamily": "Roboto", "fontSize": 10},
                        "verticalAlignment": "MIDDLE",
                        "wrapStrategy": "CLIP",
                    }
                },
                "fields": "userEnteredFormat(textFormat.fontFamily,textFormat.fontSize,verticalAlignment,wrapStrategy)",
            }
        },
    ]
    for r, px in sorted(d.row_heights.items()):
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": r, "endIndex": r + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            }
        )
    for r0, r1, c0, c1 in d.bands:
        reqs.append(
            {
                "addBanding": {
                    "bandedRange": {
                        "range": _grid(sheet_id, r0, r1, c0, c1),
                        "rowProperties": {
                            "headerColor": rgb(HEADER_BG),
                            "firstBandColor": rgb("#FFFFFF"),
                            "secondBandColor": rgb(BAND_LIGHT),
                        },
                    }
                }
            }
        )
    for s in d.styles:
        fmt = _fmt(s.fmt)
        reqs.append(
            {
                "repeatCell": {
                    "range": _grid(sheet_id, s.r0, s.r1, s.c0, s.c1),
                    "cell": {"userEnteredFormat": fmt},
                    "fields": _fields(s.fmt),
                }
            }
        )
    for r0, r1, c0, c1 in d.merges:
        reqs.append({"mergeCells": {"range": _grid(sheet_id, r0, r1, c0, c1), "mergeType": "MERGE_ALL"}})
    for r0, r1, c0, c1, side, color in d.borders:
        border = {"style": "SOLID_THICK" if side == "left" else "SOLID", "colorStyle": {"rgbColor": rgb(color)}}
        reqs.append({"updateBorders": {"range": _grid(sheet_id, r0, r1, c0, c1), side: border}})
    for c in d.charts:
        reqs.append(_chart(c, sheet_id, sheet_ids))
    # The whole tab is the worker's: anyone editing it is asked to confirm, since the next rebuild replaces it.
    reqs.append(
        {
            "addProtectedRange": {
                "protectedRange": {"range": {"sheetId": sheet_id}, "description": PROTECT_NOTE, "warningOnly": True}
            }
        }
    )
    return reqs
