# Budget Robot

Drop bank statements into a Google Drive folder; they become categorized rows in a Google Sheet that everyone in
your household can use. A small worker in Docker on any always-on machine on your network does the reading. Later
phases add a local LLM server for PDFs, unfamiliar layouts and categorizing, and learn from your corrections, so
your financial data never goes to a cloud AI service.

How it's built and why: [ARCHITECTURE.md](ARCHITECTURE.md).

## What it does

- Watches `Budget Robot/New/` in your Drive every 5 minutes.
- Reads **OFX, QFX and QBO** exactly (QBO is OFX under another name), and **CSV, XLSX and XLS**, including the
  ".xls" files many banks send that are really HTML or text. Spreadsheet layouts are recognised from their header
  row and remembered in the **Profiles** tab.
- Skips anything already imported: the same file twice, or overlapping statements. OFX files use the bank's own
  transaction ids; other files use account, date, amount and payee.
- Cleans payee names (`POS PURCHASE KROGER #0412` becomes `Kroger`) and categorizes with your **Rules** tab.
  Anything no rule covers is marked `needs review`.
- Tags moves between your own accounts (a transfer out of checking and the matching card payment) as `Transfer`,
  so they aren't counted as spending.
- Keeps each account's latest balance in **Accounts**, and records every file in **Imports**.
- Files the statement into `Processed/<year>/`, or `Failed/` with the reason in the file's Drive description.
- Reads **PDFs** with your LLM server (see [PDFs](#pdfs) below): bank and card statements become transactions,
  bills go to the **Bills** tab and pay stubs to **Paystubs**, each matched to its payment or deposit. Without an
  LLM server, PDFs wait in `New/`.
- Reads **investment statements** (see [Investments](#investments) below): what each account holds, its buys,
  sells, dividends, contributions and fees, and its value over time, which feeds **Net worth**.
- Keeps a **Dashboard** tab up to date: net worth, cash, investments and debts, this month's spending against your
  targets, income and spending by month, money in and out of investments, and what needs your attention.

Full account numbers are never stored: only the last 4 digits.

## The Sheet

| Tab | What it's for |
|---|---|
| Dashboard | The first tab: headline numbers, charts and short tables built from the others. Spending and income follow your category edits at once; net worth and investments refresh after each import. The worker rebuilds it each time, so don't edit it. |
| Transactions | One row per transaction. Edit `category`, `subcategory` and `notes` freely. Set `status` to `reviewed` once you've checked a row. |
| Budget | One row per spending category: your `monthly_target`, this month and last month, your 12-month average and a `suggested_target` from it, what's left this month, your share of total spending, and the national average for comparison. |
| Subscriptions | Every charge that repeats on a schedule (weekly to yearly), rebuilt after each import: typical and latest amount, yearly cost, next expected charge, and flags for *new*, *price increase*, *missed* and *free trial converted*. Fill in `decision` (keep, cancel, review) and `notes`; they're kept when the tab is rebuilt. |
| Bills | One row per bill read from a PDF: provider, bill and due dates, amount due, usage, category. `status` turns from `unpaid` to `paid` when the payment shows up in Transactions (the exact amount, around the due date), with the date it was paid. Unpaid bills past their due date are highlighted. |
| Paystubs | One row per pay stub: gross, taxes, deductions, net, year-to-date, and each line in `details`. `status` turns to `deposited` when the net pay arrives. |
| Holdings | What each investment account holds, from its newest statement: symbol, name, quantity, price, value, cost basis and gain. `asset_class` is a first guess (US stocks, International stocks, Bonds, Cash, Target date...); change it and your choice is kept for that symbol. |
| Investment activity | Buys, sells, dividends, contributions, withdrawals and fees. `Counts as` says how each counts: `contribution` and `withdrawal` are money you moved in or out, `income` and `fee` what the account earned and cost, `trade` a buy or sale inside the account. |
| Net worth | One row per month: cash, investments, retirement, property, debts and net worth, rebuilt after each import. |
| Research | Suggestions for merchants no rule covers, from your LLM or a web search: suggested category, reason, sources. Type `accept` (edit the category first if you like) to save a rule and fill in those transactions, or `reject`. Used once an LLM server is set. |
| Categories | Your categories. Add, rename or remove rows. |
| Rules | `pattern` + `match_type` (`exact`, `starts with`, `contains`, `regex`) → `category`. Optional `min_amount`/`max_amount` (the amount's size) and `account`. The most specific rule wins. |
| Accounts | Rename an account in the `account` column; later imports use your name. Set `type` (Checking, Credit card, Brokerage, IRA, 401(k), Home...): Net worth groups accounts by it. Add a row yourself for a home, a car or a loan no statement covers (see Net worth below). Don't change `key`. |
| Imports | What happened to each file. |
| Profiles | Spreadsheet layouts. Set `account` for a bank export that has no account column, and `negate` to `TRUE` for exports that show money out as positive. |
| Balance history | Every balance a statement has shown, per account and day. Net worth is drawn from it. |

The worker finds columns by their header names (ignoring case, spaces and underscores, so `monthly_target` below is
the **Monthly target** column), so you can add your own columns at the right or reorder them.

**How it looks.** Each time it starts and after each import, the worker styles its tabs: colored headers and tabs,
alternating rows, money, date and percent formats, and dropdowns for category, subcategory (from the Categories
tab), status, decision, match type and the like. Columns you fill in have a light yellow background. Rows that need
review are highlighted, and Budget shows over-target categories in red. Columns only the worker uses (ids, keys) are
hidden; unhide them any time. It replaces the alternating colors and conditional formatting on its own tabs each
time, so add your own highlights on a tab of your own.

**Read-only parts.** Header rows, and the columns the worker fills in (ids, dates, payees, amounts, bank text, import
details, formulas), are protected with a warning: anyone who edits them, including a sort that takes in the header
row, is asked to confirm first. The yellow columns, the Categories and Rules tabs, and any columns you add yourself
stay freely editable. Warning-only protection is used rather than locking to named editors, because the Sheet's
owner can always edit locked ranges anyway (so a lock wouldn't protect the person whose account the worker uses),
and everyone else in the household would be shut out of fixing things.

**Categories and targets.** The default categories follow the groups of the U.S. Bureau of Labor Statistics
[Consumer Expenditure Survey](https://www.bls.gov/news.release/cesan.htm), with subcategories like those in common
budgeting apps. The Budget tab shows the survey's 2025 averages per household (`national_avg_monthly`,
`national_share`) as a reference point. Your own history is the better guide: backfill about a year of statements,
then run `docker compose run --rm worker set-targets` to copy each category's suggested target (its 12-month
average, rounded up to $10) into any blank `monthly_target`. Adjust them by hand from there.

**Card exports with positive charges.** When a new spreadsheet layout has mostly positive amounts, the file goes to
`Failed/` and its row in Profiles has `negate` blank. Set it to `TRUE` (charges are positive) or `FALSE`, then move
the file back to `New/`.

## Setup on your Docker host

### 1. Google setup (once, about 10 minutes)

1. Open <https://console.cloud.google.com/>, sign in with the Google account that owns the Drive you'll use, and
   create a project (project picker at the top → **New project**), for example "Budget Robot".
2. **APIs & Services → Library**: search for and **Enable** each of Google Drive API, Google Sheets API and Google
   Docs API.
3. Open **Google Auth Platform** (search for it at the top, or go to
   <https://console.cloud.google.com/auth/overview>) and click **Get started**:
   - **App information**: app name "Budget Robot", and your own email as the user support email.
   - **Audience**: pick the first of these that you can select. Only your account signs in to the app; everyone
     else just shares the Sheet and folder.
     - **Personal** (newer projects): only you can sign in, no verification, and the sign-in doesn't expire. The
       choice can't be changed later.
     - **Internal** (only clickable for a Google Workspace account): the same benefits. The Drive you use must
       belong to that Workspace account; household members don't need to be in it.
     - **External**: then on the **Audience** page add yourself under **Test users** and click **Publish app** so
       the status is "In production"; in "Testing" Google expires the sign-in every 7 days. It stays unverified,
       which is fine for your own use: at sign-in, click **Advanced** and continue past the warning.
   - **Contact information**: your email. Agree to the policy and click **Create**.
4. **Clients → Create client**, application type **Desktop app**, any name. Google shows the client id and secret
   **only once**: download the JSON there, or copy both values into `.env` as `BUDGET_ROBOT_GOOGLE_CLIENT_ID` and
   `BUDGET_ROBOT_GOOGLE_CLIENT_SECRET`.

You don't need to add scopes under Data Access: the worker asks for Drive, Sheets and Docs access when you sign in.

### 2. The worker

```bash
git clone <this repository> budget-robot && cd budget-robot
cp .env.example .env                       # adjust TZ if needed
mkdir -p data/secrets data/state && chmod 700 data/secrets
cp ~/Downloads/client_secret_*.json data/secrets/client_secret.json   # or put the id and secret in .env
sudo chown -R 1000:1000 data               # the container runs as uid 1000
docker compose build
```

Sign in once:

```bash
docker compose run --rm worker auth
```

Open the link it prints in any browser and approve. Google then sends the browser to a `http://localhost:8765/...`
page that won't load; that's expected. Copy that page's whole address from the address bar, paste it at the
`Address:` prompt and press Enter. You should see `Signed in`, and `data/secrets/token.json` now exists. (The address
holds a one-time code that expires in a few minutes, so paste it promptly and don't share it.)

Then create the folders and the Sheet, and start it:

```bash
docker compose run --rm worker init        # prints the Sheet and folder links
docker compose up -d
docker compose logs -f                     # watch the first imports
```

### 3. Your LLM server and web research (optional)

Without an LLM server, only your Rules categorize. To have your own OpenAI-compatible server categorize the rest,
set in `.env`:

```bash
BUDGET_ROBOT_LLM_URL=http://your-llm-server:8080/v1
#BUDGET_ROBOT_LLM_MODEL=a-model-name     # empty = the server's default
```

Confident answers are applied (`confidence` shows `llm 0.92`); the rest go to the **Research** tab for you.

For merchants the model doesn't recognise, the worker can look them up on the web through a private
[SearxNG](https://docs.searxng.org/) container that Compose runs next to it. Only the merchant name, with digits
removed, is searched; amounts, dates and person-to-person payments (Zelle, Venmo, checks and the like) never are.
Research suggestions always wait for your `accept`. To turn it on, add to `.env`:

```bash
BUDGET_ROBOT_SEARXNG_URL=http://searxng:8080
SEARXNG_SECRET=<output of: openssl rand -hex 32>
```

### PDFs

With an LLM server set, PDFs in `New/` are read too. The worker takes the text of each page (scanned pages go
through OCR first), asks the model what the document is, then asks for its numbers against a strict JSON schema:

- **Bank and card statements** become transactions, like an OFX file. The opening balance plus the transactions
  must equal the closing balance, or the model is asked once more with the difference, and the file goes to
  `Failed/` if it still doesn't add up. A PDF statement of an account you also import as OFX or CSV is recognised
  by its last 4 digits, and transactions already there (same amount, within 2 days) are skipped, whichever came
  first.
- **Bills** (utilities, phone, internet, insurance) go to the **Bills** tab. When the payment is found, the bill is
  marked `paid`; if the payment's payee names the provider and has no category yet, it gets the bill's category and
  an exact rule (created by `bill`) so later payments are categorized without the bill.
- **Pay stubs** go to the **Paystubs** tab once gross minus taxes and deductions equals net. The deposit is marked
  `Income / Paycheck`. Insurance taken out of your pay (medical, dental, vision, life, AD&D, disability, ID theft,
  ...) never reaches the bank, so each such line becomes a spending row in a pretend account, `Pay stub deductions`,
  with one `Income / Paycheck` row per stub for the same total: spending counts the premiums and the account nets
  to zero. Taxes, retirement and HSA/FSA lines are left out. Pay stub lines are named however your employer
  abbreviates them, so add a rule with account `Pay stub deductions` to count a line the defaults miss (pattern
  = the line's name, e.g. `Health Investme`) or to leave one out (a Transfer category). Runs after every import and
  when the worker starts.
- **Investment statements** give the account's value, its holdings (which must add up to that value) and the
  period's contributions, withdrawals, income and fees. See [Investments](#investments).
- Anything else (tax forms, receipts, letters) goes to `Failed/` with the reason.

If the LLM server is down, a PDF waits in `New/` and is tried at the next poll, three times before it goes to
`Failed/`. Password-protected PDFs need an unlocked copy. Long statements are read a few pages at a time. Answers
are long, so PDFs get their own limits:

```bash
#BUDGET_ROBOT_LLM_PDF_MODEL=             # empty = BUDGET_ROBOT_LLM_MODEL
#BUDGET_ROBOT_LLM_RETRY_MODEL=           # a stronger model for the second try
#BUDGET_ROBOT_LLM_PDF_MAX_TOKENS=16000
#BUDGET_ROBOT_LLM_PDF_TIMEOUT_SECONDS=600
```

and start with the `research` profile: `docker compose --profile research up -d`.

### Investments

Download from each investment firm whatever it offers, oldest first if you're backfilling, and drop it in `New/`:

- **OFX or QFX** (often "Quicken" or "Web Connect" downloads) is best: positions, cash and every transaction with the
  firm's own ids, so nothing is counted twice. 401(k) contributions (yours and your employer's) are recognised.
- **CSV or Excel** exports of **positions** (symbol, quantity, value, cost basis) and of **activity** or history
  (date, action, symbol, amount) are recognised by their column names. A positions export's date is taken from the
  file ("as of", "downloaded") or its name, else the day it's imported. Exports that don't name the firm are matched
  to an account already in the Sheet by its last 4 digits.
- **PDF statements** (with an LLM server): value, holdings and the period's totals. The totals are used only for
  periods no OFX or CSV activity covers.

Holdings are replaced only by a newer statement of the same account. Contributions and withdrawals are tied to the
bank transaction that paid them (equal and opposite, within 4 days), which gets the category
`Savings & investing` (`Retirement` or `Brokerage`), so it isn't counted as spending.

**Net worth** is each account's balance at the end of each month: the newest statement balance on or before that
day, plus the account's transactions since. Before an account's first statement, a bank or card balance is worked
back through its transactions (marked in `Estimated from transactions`); investment accounts start at their first
statement. Debts always count as negative. Set each account's `type` in **Accounts** so it lands in the right group.

**Your home** (or a car, or a loan without statements) has no statements, so you type its value in. Add a row to
**Accounts** with a name in `account`, `type` Home (or Real estate, Vehicle, Property; Mortgage or Loan for a debt),
the value in `balance` and the date it's for in `balance_date` (left blank, it's today). Within one poll it gets a key
and `you` as its source, the value goes into **Balance history**, and Net worth and the Dashboard count it from that
date on. When you have a newer value (a Zillow estimate, an appraisal, the loan's balance), type it over the old one
with its date: each date is kept as history, and a second value for the same date replaces the first. To fill in the
past, add rows to **Balance history** with just `date`, `account` (the same name) and `balance`.
`dashboard` rebuilds Net worth and the Dashboard on demand.

Share the **Budget Robot** folder and the **Budget Robot** Sheet with anyone else in the household as Editor. They
can drop files into `New/` and edit categories too.

### Day to day

- Drop statements into `New/`. Within 5 minutes they're in the Sheet.
- `docker compose run --rm worker run-once` imports right away.
- Check the **Research** tab for suggestions waiting for `accept` or `reject`.
  `retry-research` clears rows that got no suggestion, so they're asked about again.
- Review the **Subscriptions** tab now and then for services you no longer use (`subscriptions` rebuilds it on demand).
- The **Dashboard** is the place to start; `dashboard` rebuilds it and Net worth right away.
- `docker ps` shows the container as unhealthy if no poll has succeeded for 30 minutes (for example, an expired
  sign-in: run `auth` again).

## Development

```bash
uv sync
git config core.hooksPath .githooks      # privacy scan before every commit
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy src
```

### Keeping personal info out of this public repo

`scripts/privacy_scan.py` fails on statement files, Google credentials and tokens, emails, SSNs, card numbers that
pass the Luhn check, bank routing numbers, other long numbers outside the test fixtures, and words from a private
denylist. It runs in the pre-commit hook (with gitleaks too, if installed) and in the **Privacy scan** workflow on
every push and pull request, which also runs gitleaks over the whole history. Its findings never print the value
itself, since CI logs here are public.

Your private denylist (your names, street, employer, real account digits) never goes in the repo: add it as a
repository secret named `PRIVACY_DENYLIST`, one entry per line, and locally in `~/.config/budget-robot/denylist`.

Tests run against in-memory stand-ins for Drive and the Sheet, with fake statements in `tests/fixtures/`.

```
src/budget_robot/
  cli.py          auth, init, run-once, serve, dashboard, healthcheck
  pipeline.py     one pass over New/
  parsers/        ofx.py (OFX/QFX/QBO, bank and investment), tabular.py (CSV/XLSX/XLS + profiles),
                  invest_table.py (investment positions and activity exports), pdf.py (text and OCR)
  documents.py    reading PDFs with the LLM, and the checks their numbers must pass
  match.py        bills to payments, pay stubs to deposits
  payroll.py      insurance deducted from pay, as spending
  investments.py  asset classes, net worth by month, contributions to bank transfers
  dashboard.py    the Dashboard tab: tiles, tables, charts
  categorize.py   payee clean-up and rules
  transfers.py    pairing transfers between your accounts
  recurring.py    subscriptions and other recurring charges
  research.py     LLM categorizing and web research, the Research tab
  llm.py          OpenAI-compatible client asking for JSON
  sheet.py        Sheet reads and writes (Google and in-memory)
  sheet_format.py colors, number formats, dropdowns and highlights
  drive.py        Drive folders (Google and in-memory)
  schema.py       tabs, columns, default categories, Budget formulas
  google_auth.py  OAuth sign-in and token storage
```

## Roadmap

1. **Statements to Sheet** (done): the importers, rules, transfers, budget tab and privacy scan described above.
2. **Local LLM** (in progress): your LLM server categorizes what rules don't cover, with web research for merchants
   it doesn't recognise (done); next, your corrections become rules and it proposes profiles for new layouts.
3. **PDFs** (done): statements, bills and pay stubs, OCR for scans, balance checks, matching to payments.
4. **Investments and reporting** (in progress): holdings, investment activity, net worth and the dashboard (done);
   next, monthly summary Docs.

Possible later: connecting accounts through an aggregator such as Plaid. See [ARCHITECTURE.md](ARCHITECTURE.md).
