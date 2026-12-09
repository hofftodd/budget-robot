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
    BUDGET: ["category", "monthly_target", "this_month", "last_month", "remaining_this_month"],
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
    PROFILES: ["fingerprint", "name", "account", "institution", "negate", "date_format", "columns", "created_by"],
}

# Order of tabs in a new Sheet.
TAB_ORDER = [TRANSACTIONS, BUDGET, CATEGORIES, RULES, ACCOUNTS, IMPORTS, PROFILES]

# kind: expense, income or transfer. Budget rows are made for the expense categories.
DEFAULT_CATEGORIES: list[tuple[str, str, str]] = [
    ("Income", "Paycheck", "income"),
    ("Income", "Interest & dividends", "income"),
    ("Income", "Refunds", "income"),
    ("Income", "Other income", "income"),
    ("Housing", "Mortgage or rent", "expense"),
    ("Housing", "Property tax", "expense"),
    ("Housing", "Home insurance", "expense"),
    ("Housing", "Maintenance & repairs", "expense"),
    ("Utilities", "Electric", "expense"),
    ("Utilities", "Gas", "expense"),
    ("Utilities", "Water & sewer", "expense"),
    ("Utilities", "Trash", "expense"),
    ("Utilities", "Internet", "expense"),
    ("Utilities", "Phone", "expense"),
    ("Food", "Groceries", "expense"),
    ("Food", "Restaurants", "expense"),
    ("Transportation", "Fuel", "expense"),
    ("Transportation", "Car payment", "expense"),
    ("Transportation", "Car insurance", "expense"),
    ("Transportation", "Maintenance", "expense"),
    ("Health", "Medical", "expense"),
    ("Health", "Pharmacy", "expense"),
    ("Health", "Insurance", "expense"),
    ("Shopping", "General", "expense"),
    ("Shopping", "Clothing", "expense"),
    ("Shopping", "Household", "expense"),
    ("Subscriptions", "", "expense"),
    ("Entertainment", "", "expense"),
    ("Travel", "", "expense"),
    ("Gifts & donations", "", "expense"),
    ("Personal care", "", "expense"),
    ("Education", "", "expense"),
    ("Fees & interest", "", "expense"),
    ("Taxes", "", "expense"),
    ("Savings & investing", "", "transfer"),
    ("Transfer", "", "transfer"),
    ("Uncategorized", "", "expense"),
]


def col_letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    letters = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def budget_formulas(row: int) -> dict[str, str]:
    """Formulas for one Budget row. Spending is negative in Transactions, so it's flipped to show as positive."""
    t = TABS[TRANSACTIONS]
    amount = f"{TRANSACTIONS}!${col_letter(t.index('amount'))}:${col_letter(t.index('amount'))}"
    category = f"{TRANSACTIONS}!${col_letter(t.index('category'))}:${col_letter(t.index('category'))}"
    month = f"{TRANSACTIONS}!${col_letter(t.index('month'))}:${col_letter(t.index('month'))}"
    return {
        "this_month": f'=-SUMIFS({amount},{category},$A{row},{month},TEXT(TODAY(),"yyyy-mm"))',
        "last_month": f'=-SUMIFS({amount},{category},$A{row},{month},TEXT(EDATE(TODAY(),-1),"yyyy-mm"))',
        "remaining_this_month": f'=IF($B{row}="","",$B{row}-$C{row})',
    }
