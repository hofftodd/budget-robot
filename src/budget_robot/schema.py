"""The Budget Sheet's tabs and columns.

The worker finds columns by their header text, so you can add your own columns to the right of these, or
reorder them, without breaking anything. Don't rename the headers it uses.
"""

from __future__ import annotations

TRANSACTIONS = "Transactions"
CATEGORIES = "Categories"
RULES = "Rules"
ACCOUNTS = "Accounts"
BUDGET = "Budget"
IMPORTS = "Imports"
PROFILES = "Profiles"
SUBSCRIPTIONS = "Subscriptions"
RESEARCH = "Research"
BILLS = "Bills"
PAYSTUBS = "Paystubs"
HOLDINGS = "Holdings"
INVESTMENTS = "Investment activity"
BALANCES = "Balance history"
NET_WORTH = "Net worth"
# Built by the worker from the other tabs (formulas, values and charts); it has no header row and isn't in TABS.
DASHBOARD = "Dashboard"

TABS: dict[str, list[str]] = {
    TRANSACTIONS: [
        "id",
        "date",
        "month",
        "account",
        "payee",
        "amount",
        "category",
        "subcategory",
        "status",
        "confidence",
        "transfer_id",
        "notes",
        "payee_raw",
        "memo",
        "source_file",
        "imported_at",
        "ai_category",
        "rule_id",
    ],
    BUDGET: [
        "category",
        "monthly_target",
        "this_month",
        "last_month",
        "avg_12_months",
        "suggested_target",
        "remaining_this_month",
        "your_share",
        "national_avg_monthly",
        "national_share",
    ],
    CATEGORIES: ["category", "subcategory", "kind"],
    RULES: [
        "id",
        "pattern",
        "match_type",
        "category",
        "subcategory",
        "min_amount",
        "max_amount",
        "account",
        "created_by",
        "notes",
    ],
    ACCOUNTS: ["account", "institution", "type", "last4", "balance", "balance_date", "source", "updated_at", "key"],
    IMPORTS: [
        "imported_at",
        "file_name",
        "status",
        "rows_added",
        "duplicates",
        "accounts",
        "message",
        "file_id",
        "md5",
    ],
    SUBSCRIPTIONS: [
        "payee",
        "cadence",
        "typical_amount",
        "latest_amount",
        "yearly_cost",
        "status",
        "flags",
        "decision",
        "notes",
        "category",
        "charges",
        "first_charge",
        "last_charge",
        "next_expected",
        "key",
    ],
    # Suggestions for merchants no rule covers, waiting for "accept" or "reject" in decision. Also the cache: a
    # merchant listed here is never asked about or searched again.
    RESEARCH: [
        "payee",
        "suggested_category",
        "suggested_subcategory",
        "confidence",
        "reason",
        "decision",
        "status",
        "transactions",
        "sources",
        "searched_at",
        "key",
    ],
    # Read from PDFs. Each is matched to its payment or deposit in Transactions when that arrives.
    BILLS: [
        "provider",
        "bill_date",
        "due_date",
        "amount_due",
        "status",
        "paid_on",
        "category",
        "subcategory",
        "usage",
        "period_start",
        "period_end",
        "last4",
        "notes",
        "transaction_id",
        "source_file",
        "imported_at",
        "key",
    ],
    PAYSTUBS: [
        "employer",
        "pay_date",
        "gross",
        "taxes",
        "deductions",
        "net",
        "status",
        "deposited_on",
        "ytd_gross",
        "ytd_net",
        "details",
        "period_start",
        "period_end",
        "notes",
        "transaction_id",
        "source_file",
        "imported_at",
        "key",
    ],
    PROFILES: ["fingerprint", "name", "account", "institution", "negate", "date_format", "columns", "created_by"],
    # What each investment account holds, from its newest statement (older rows for that account are replaced).
    # asset_class is yours to change; it's kept for that symbol when the holdings are replaced.
    HOLDINGS: [
        "account",
        "symbol",
        "name",
        "asset_class",
        "quantity",
        "price",
        "value",
        "cost_basis",
        "gain",
        "as_of",
        "security_type",
        "source_file",
        "account_key",
        "key",
    ],
    # Buys, sells, dividends, contributions, withdrawals and fees in investment accounts. flow says how each counts:
    # contribution and withdrawal are money you moved in or out; income and fee are what the account earned and
    # cost; trade is a buy or sale inside the account.
    INVESTMENTS: [
        "date",
        "account",
        "action",
        "flow",
        "symbol",
        "security",
        "quantity",
        "price",
        "amount",
        "description",
        "notes",
        "source_file",
        "imported_at",
        "transaction_id",
        "id",
    ],
    # Every balance a statement has shown, so net worth can be drawn over time.
    BALANCES: ["date", "account", "balance", "source", "account_key", "key"],
    # Rebuilt from Balance history (and Transactions, between statements) after each import.
    NET_WORTH: [
        "month",
        "cash",
        "investments",
        "retirement",
        "property",
        "debts",
        "net_worth",
        "change",
        "estimated",
        "new_accounts",
    ],
}

# Order of the tabs, most useful first: the ones people read or type into, then the worker's working data.
# The Dashboard, added later, goes before them all; the worker puts the tabs back in this order each time it
# rebuilds the Dashboard (dashboard.requests). Tabs of your own go after these.
TAB_ORDER = [
    BUDGET,
    SUBSCRIPTIONS,
    HOLDINGS,
    NET_WORTH,
    ACCOUNTS,
    BILLS,
    PAYSTUBS,
    INVESTMENTS,
    RESEARCH,
    RULES,
    CATEGORIES,
    TRANSACTIONS,
    BALANCES,
    IMPORTS,
    PROFILES,
]

# The worker's back-office tabs, hidden each time it rebuilds the Dashboard so the Sheet shows only the tabs
# people use. To look at one: right-click any tab > View hidden sheets (it's hidden again on the next rebuild).
HIDDEN_TABS = frozenset(
    {BILLS, PAYSTUBS, INVESTMENTS, RESEARCH, RULES, CATEGORIES, TRANSACTIONS, BALANCES, IMPORTS, PROFILES}
)

# Account types (the Accounts tab's type column) and how net worth groups them. Debts count as negative whatever
# sign the bank gives their balance. A type not listed counts as cash, unless the account has holdings. Property (a
# home, a car) has no statements: add a row to Accounts yourself and type in its value and the date (see
# Book.sync_manual_accounts).
CASH_TYPES = ["Checking", "Savings", "Money market", "CD"]
DEBT_TYPES = ["Credit card", "Credit line", "Loan", "Mortgage"]
RETIREMENT_TYPES = ["IRA", "Roth IRA", "401(k)", "403(b)", "Pension"]
INVESTMENT_TYPES = ["Investment", "Brokerage", "HSA", "529"]
PROPERTY_TYPES = ["Home", "Real estate", "Vehicle", "Property"]
ACCOUNT_TYPES = [*CASH_TYPES, *DEBT_TYPES, *INVESTMENT_TYPES, *RETIREMENT_TYPES, *PROPERTY_TYPES, "Other"]

# Default categories: (category, subcategory, kind). kind is expense, income or transfer; the Budget tab gets one
# row per expense category. The groups follow the U.S. Bureau of Labor Statistics Consumer Expenditure Survey, so
# your spending lines up with the national benchmarks below, and the subcategories follow common budgeting apps.
DEFAULT_CATEGORIES: list[tuple[str, str, str]] = [
    ("Income", "Paycheck", "income"),
    ("Income", "Bonus", "income"),
    ("Income", "Interest & dividends", "income"),
    ("Income", "Refunds & reimbursements", "income"),
    ("Income", "Other income", "income"),
    ("Housing", "Mortgage or rent", "expense"),
    ("Housing", "Property tax", "expense"),
    ("Housing", "HOA fees", "expense"),
    ("Housing", "Home insurance", "expense"),
    ("Housing", "Maintenance & repairs", "expense"),
    ("Housing", "Home improvement", "expense"),
    ("Utilities", "Electric", "expense"),
    ("Utilities", "Gas & heating fuel", "expense"),
    ("Utilities", "Water & sewer", "expense"),
    ("Utilities", "Trash & recycling", "expense"),
    ("Utilities", "Internet & TV", "expense"),
    ("Utilities", "Phone", "expense"),
    ("Household", "Supplies", "expense"),
    ("Household", "Furniture & appliances", "expense"),
    ("Household", "Services (cleaning, lawn, security)", "expense"),
    ("Food", "Groceries", "expense"),
    ("Food", "Restaurants", "expense"),
    ("Food", "Coffee & snacks", "expense"),
    ("Food", "Alcohol", "expense"),
    ("Transportation", "Car payment", "expense"),
    ("Transportation", "Fuel & charging", "expense"),
    ("Transportation", "Car insurance", "expense"),
    ("Transportation", "Maintenance & repairs", "expense"),
    ("Transportation", "Registration & fees", "expense"),
    ("Transportation", "Parking & tolls", "expense"),
    ("Transportation", "Rideshare & transit", "expense"),
    ("Health", "Health insurance", "expense"),
    ("Health", "Doctors & dental", "expense"),
    ("Health", "Pharmacy", "expense"),
    ("Health", "Vision", "expense"),
    ("Health", "Fitness", "expense"),
    ("Insurance", "Life & disability", "expense"),
    ("Insurance", "Umbrella & other", "expense"),
    ("Clothing & personal care", "Clothing & shoes", "expense"),
    ("Clothing & personal care", "Haircuts & personal care", "expense"),
    ("Entertainment", "Streaming & subscriptions", "expense"),
    ("Entertainment", "Hobbies", "expense"),
    ("Entertainment", "Events & outings", "expense"),
    ("Entertainment", "Books & media", "expense"),
    ("Entertainment", "Pets", "expense"),
    ("Travel", "Flights & transport", "expense"),
    ("Travel", "Lodging", "expense"),
    ("Travel", "Vacation spending", "expense"),
    ("Education", "Tuition", "expense"),
    ("Education", "Books & supplies", "expense"),
    ("Education", "Student loans", "expense"),
    ("Giving", "Charity", "expense"),
    ("Giving", "Gifts", "expense"),
    ("Shopping", "General & online", "expense"),
    ("Shopping", "Electronics", "expense"),
    ("Children", "Childcare", "expense"),
    ("Children", "Activities", "expense"),
    ("Financial", "Bank fees", "expense"),
    ("Financial", "Interest charges", "expense"),
    ("Financial", "Taxes", "expense"),
    ("Financial", "Professional services", "expense"),
    ("Cash & ATM", "", "expense"),
    ("Uncategorized", "", "expense"),
    ("Savings & investing", "Retirement", "transfer"),
    ("Savings & investing", "Brokerage", "transfer"),
    ("Savings & investing", "Emergency fund", "transfer"),
    ("Transfer", "", "transfer"),
]

# National benchmark per budget category: average monthly spending per U.S. household and its share of total
# spending, from the BLS Consumer Expenditure Survey for 2025 (released 2026; $81,905 a year on average).
# https://www.bls.gov/news.release/cesan.htm  Blank where the survey has no matching group.
BENCHMARK_SOURCE = "BLS Consumer Expenditure Survey 2025"
BENCHMARKS: dict[str, tuple[int, float]] = {
    "Housing": (1469, 0.215),  # shelter $17,626
    "Utilities": (411, 0.060),  # utilities, fuels and public services $4,931
    "Household": (436, 0.064),  # operations, supplies, furnishings $5,233
    "Food": (939, 0.138),  # food $10,633 + alcohol $630
    "Transportation": (1124, 0.165),  # $13,492
    "Health": (539, 0.079),  # healthcare $6,470
    "Insurance": (848, 0.124),  # personal insurance and pensions $10,175, mostly payroll deductions
    "Clothing & personal care": (250, 0.037),  # apparel $2,010 + personal care $986
    "Entertainment": (350, 0.051),  # entertainment $4,084 + reading $114
    "Education": (132, 0.019),  # $1,583
    "Giving": (186, 0.027),  # cash contributions $2,237
}


# What the header row shows. The worker works with the keys above; headers are matched back to keys ignoring case,
# spaces and underscores, so "Monthly target" and "monthly_target" both work. Anything not listed is the key with
# spaces and a capital first letter.
LABELS: dict[str, str] = {
    "id": "ID",
    "payee_raw": "Bank text",
    "ai_category": "AI category",
    "transfer_id": "Transfer ID",
    "rule_id": "Rule ID",
    "file_id": "File ID",
    "md5": "MD5",
    "last4": "Last 4",
    "avg_12_months": "12-month average",
    "national_avg_monthly": "National avg / month",
    "remaining_this_month": "Left this month",
    "imported_at": "Imported",
    "updated_at": "Updated",
    "searched_at": "Searched",
    "balance_date": "Balance as of",
    "min_amount": "Min amount",
    "max_amount": "Max amount",
    "suggested_category": "Suggested category",
    "suggested_subcategory": "Suggested subcategory",
    "transactions": "Transactions",
    "rows_added": "Rows added",
    "transaction_id": "Transaction ID",
    "ytd_gross": "YTD gross",
    "ytd_net": "YTD net",
    "asset_class": "Asset class",
    "cost_basis": "Cost basis",
    "as_of": "As of",
    "security_type": "Security type",
    "account_key": "Account key",
    "flow": "Counts as",
    "net_worth": "Net worth",
    "estimated": "Estimated from transactions",
    "new_accounts": "First counted (not in Change)",
}


def label(key: str) -> str:
    """The header text for a column key."""
    if key in LABELS:
        return LABELS[key]
    text = key.replace("_", " ")
    return text[:1].upper() + text[1:]


def _squash(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


_BY_SQUASHED: dict[str, str] = {}
for _cols in TABS.values():
    for _k in _cols:
        _BY_SQUASHED.setdefault(_squash(_k), _k)
        _BY_SQUASHED.setdefault(_squash(label(_k)), _k)


def key_of(header: str) -> str:
    """The column key for a header cell: a label, the key itself, or (for your own columns) the text as it is."""
    text = str(header).strip()
    return _BY_SQUASHED.get(_squash(text), text) if text else text


def col_letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    letters = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


UNCATEGORIZED = "Uncategorized"


def budget_formulas(row: int, category_name: str = "") -> dict[str, str]:
    """Formulas for one Budget row. Spending is negative in Transactions, so it's flipped to show as positive.

    The Uncategorized row also counts money out that has no category yet, so the Budget tab shows all spending.
    """
    t = TABS[TRANSACTIONS]
    b = TABS[BUDGET]

    def tcol(name: str) -> str:
        letter = col_letter(t.index(name))
        return f"{TRANSACTIONS}!${letter}:${letter}"

    def bcell(name: str) -> str:
        return f"${col_letter(b.index(name))}{row}"

    amount, category, date = tcol("amount"), tcol("category"), tcol("date")
    first_of_month = "(EOMONTH(TODAY(),-1)+1)"
    avg_letter = col_letter(b.index("avg_12_months"))
    avg_col = f"${avg_letter}$2:${avg_letter}"

    blank_too = category_name == UNCATEGORIZED

    def spent(start: str, end: str) -> str:
        # By date range, not the month column, so it works however Sheets displays that column.
        dates = f'{date},">="&{start},{date},"<"&{end}'
        total = f"-SUMIFS({amount},{category},$A{row},{dates})"
        if blank_too:
            total += f'-SUMIFS({amount},{category},"",{amount},"<0",{dates})'
        return total

    return {
        "this_month": "=" + spent(first_of_month, f"EDATE({first_of_month},1)"),
        "last_month": "=" + spent(f"EDATE({first_of_month},-1)", first_of_month),
        # The last 12 full months, divided by the months that have any data, so a partial backfill still averages.
        "avg_12_months": (
            f"=IFERROR(({spent(f'EDATE({first_of_month},-12)', first_of_month)})"
            f'/MAX(1,MIN(12,DATEDIF(MIN({date}),{first_of_month},"M"))),0)'
        ),
        "suggested_target": f'=IF({bcell("avg_12_months")}<=0,"",CEILING({bcell("avg_12_months")},10))',
        "remaining_this_month": (
            f'=IF({bcell("monthly_target")}="","",{bcell("monthly_target")}-{bcell("this_month")})'
        ),
        "your_share": f'=IFERROR({bcell("avg_12_months")}/SUM({avg_col}),"")',
    }
