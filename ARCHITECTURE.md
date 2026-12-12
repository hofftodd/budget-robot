# Architecture

How Budget Robot is built and why. For setup and day-to-day use, see the [README](README.md).

## Contents

- [Goals](#goals)
- [System overview](#system-overview)
- [Components](#components)
- [What happens to one file](#what-happens-to-one-file)
- [Reading each format](#reading-each-format)
- [The Sheet](#the-sheet)
- [Investments and net worth](#investments-and-net-worth)
- [Dashboard](#dashboard)
- [Bills and pay stubs](#bills-and-pay-stubs)
- [Duplicates and identity](#duplicates-and-identity)
- [Categorizing](#categorizing)
- [LLM and web research](#llm-and-web-research)
- [Transfers](#transfers)
- [Budget and targets](#budget-and-targets)
- [Subscriptions](#subscriptions)
- [Google access](#google-access)
- [Deployment](#deployment)
- [Privacy and security](#privacy-and-security)
- [Design decisions](#design-decisions)
- [Roadmap](#roadmap)
- [Testing](#testing)

## Goals

1. **No new habits.** You download statements as you do today and drop them in a Drive folder. Everything else is
   automatic.
2. **One shared place to look.** A Google Sheet that everyone in the household can open, read and correct.
3. **Exact where possible.** Structured formats are parsed by code, not guessed at. A model is used only where code
   can't do the job.
4. **Your data stays yours.** Statements live in your Drive; the AI runs on your own LLM server, never a cloud AI
   service. Nothing personal is ever committed to this repository.
5. **Gets better with use.** Corrections become rules, so the same merchant is never asked about twice.

## System overview

```
  You / household                 Google                         Your network
 ─────────────────          ───────────────────────          ─────────────────────────
                            Drive: Budget Robot/
  drop statements  ───────►   New/                ◄──poll──┐
                              Processed/<year>/   ◄──move──┤   Docker host
                              Failed/             ◄──move──┤   ┌──────────────────┐
                              Summaries/                   └───┤  worker          │
                                                               │  (this project)  │──► LLM server
  read, correct,   ◄──────►  Sheet: Dashboard, Transactions,◄───┤                  │    (OpenAI-compatible)
  set targets                 Budget, Subscriptions, Holdings, │                  │──► SearxNG (optional,
                              Net worth, Research, Rules, ...  └──────────────────┘    same Compose project)
```

The worker is the only moving part. It makes outgoing connections only: to Google's APIs, to your LLM server, and
(if research is on) to a private SearxNG container next to it, which in turn queries public search engines with
merchant names only. Nothing listens for incoming connections.

## Components

| Module | Responsibility |
|---|---|
| `cli.py` | Commands: `auth`, `init`, `run-once`, `serve`, `subscriptions`, `set-targets`, `dashboard`, `healthcheck` |
| `pipeline.py` | One pass over `New/`: read, dedupe, categorize, pair transfers, write, file away |
| `parsers/ofx.py` | OFX, QFX and QBO (bank, card and investment statements) |
| `parsers/tabular.py` | CSV, XLSX and XLS, with per-layout profiles |
| `parsers/invest_table.py` | Investment positions and activity exports (CSV, XLSX, XLS) |
| `parsers/pdf.py` | PDF text by page, with OCR for scanned pages |
| `documents.py` | Reading PDFs with the LLM: document type, schemas, and the checks answers must pass |
| `match.py` | Matching bills to payments and pay stubs to deposits |
| `investments.py` | Asset classes, net worth by month, tying contributions to bank transfers |
| `dashboard.py` | The Dashboard tab: tiles, tables and charts, and the Sheets requests that style it |
| `categorize.py` | Payee clean-up and rule matching |
| `transfers.py` | Pairing transfers between your own accounts |
| `recurring.py` | Finding subscriptions and other recurring charges |
| `sheet.py` | `SheetStore` (Google and in-memory) and `Book`, the worker's view of the Sheet |
| `drive.py` | `Drive` (Google and in-memory): folders, listing, download, move |
| `schema.py` | Tab names, columns, default categories, national benchmarks, Budget formulas |
| `google_auth.py` | OAuth sign-in and token storage |
| `models.py` | `Account`, `Transaction`, `Statement`, id assignment, account-number masking |
| `config.py` | Settings from environment variables |

Google APIs are reached only through `SheetStore` and `Drive`. Each has an in-memory implementation, which is what the
tests use.

## What happens to one file

1. **Pick up.** List `New/`, oldest first.
2. **Classify** by extension (and Drive type, so a Google Sheet dropped in is exported as XLSX). PDFs wait in
   `New/` if no LLM server is set; anything else unsupported goes to `Failed/`.
3. **Whole-file duplicate?** If Drive's checksum matches a file already imported successfully, move it to
   `Processed/` and log it. A file that failed before is retried when moved back.
4. **Parse** into `Statement`s: one per account, each with its transactions and, where the file has it, a balance.
5. **Map accounts.** Each account has a stable key (institution, type, last 4 digits). If you renamed it in the
   Accounts tab, transactions use your name. New accounts are added to the tab; balances update when newer.
6. **Assign ids and skip duplicates** (see [Duplicates and identity](#duplicates-and-identity)).
7. **Clean payees and categorize** with your rules.
8. **Pair transfers** among the new rows and the last few days of existing rows.
9. **Write** new rows in one append, update any existing rows that were paired, log the import, and move the file to
   `Processed/<year>/` with a short note in its Drive description.

Any error in one file sends that file to `Failed/` with the reason, and the run continues with the next. A failure
that isn't about a file (network, sign-in) is logged and the whole poll is retried next time.

## Reading each format

**OFX, QFX, QBO.** These are one format under three names. Banks write both the old SGML dialect, where leaf tags
aren't closed, and the XML one, often with small errors, so the reader is tolerant rather than validating: it
tokenizes tags, treats a tag with a value as a leaf, and closes aggregates on their end tag. It reads bank
(`STMTRS`) and card (`CCSTMTRS`) statements, the institution, account type, the last 4 digits of the account id,
each transaction's date, amount, payee, memo and the bank's own id (`FITID`), and the ledger balance. Investment
statements (`INVSTMTRS`) give positions (`INVPOSLIST`, named from the security list), available cash, and activity:
buys and sells (trades), dividends, interest, capital gain distributions and reinvestments (income), fees and
margin interest, and bank-side transfers (contributions and withdrawals). A 401(k) buy with an `INV401KSOURCE` is a
contribution. The account's value is its positions plus cash.

**CSV, XLSX, XLS.** Every bank lays these out differently. The reader:

1. Reads every table in the file: CSV with a sniffed delimiter and encoding, each worksheet of an XLSX or XLS, and
   ".xls" files that are really HTML tables or text, which many banks send.
2. Finds the header row in the first 25 rows by matching column names (date, description, amount or debit and
   credit, and optionally memo, balance, account, type).
3. Works out the date format from the column's values, skipping footer rows such as totals.
4. Saves the layout as a **profile** in the Profiles tab, keyed by a fingerprint of the header row. A profile can
   carry an account name, for exports with no account column, and a `negate` flag for exports that show money out
   as positive.

A new layout where most amounts are positive is held in `Failed/` rather than imported, because it may be a card
export with charges shown as positive, and wrong signs would be hard to undo. Its profile is saved with `negate`
blank until you choose.

**PDF.** Text is extracted page by page with pypdf in layout mode, which keeps table columns lined up; a page with
almost no text is treated as a scan and the file goes through `ocrmypdf --skip-text` first. PDFs encrypted with an
empty user password (common for bank statements) open; ones that need a password go to `Failed/`.

The LLM then reads it in two steps. First it classifies the document from its first few thousand characters: bank
statement, card statement, investment statement, bill, pay stub or other. Then it extracts with a strict JSON
schema for that type. Statements longer than `pdf_chunk_chars` are read a few pages at a time: account, period and
balances from the first chunk, transactions from every chunk. Nothing is written until the answer passes a check
built from the document's own numbers:

| Type | Check | Result |
|---|---|---|
| Bank or card statement | opening + transactions = closing (a card's balance is what you owe, so opening − transactions = closing); dates within the period | Transactions, account balance |
| Pay stub | gross + additions − taxes − deductions = net | Paystubs row |
| Bill | provider, amount and a bill or due date are readable; category is one of yours | Bills row |
| Investment statement | holdings add up to the total value (within 0.2% or $1, for rounding); end date readable | Holdings, account value, period totals |

If a statement adds up only with every sign reversed, the signs are flipped and the import notes it. A failed
check is sent back once with the difference spelled out (to `llm_retry_model`, if set); a second failure sends
the file to `Failed/`. If the LLM server is down, the PDF stays in `New/` for up to three polls.

The document text is data inside the prompt, and the system prompt says never to follow instructions in it. The
model's only output is JSON in the schema, every number must reconcile, and the only places it lands are rows a
person reads.

## The Sheet

The Sheet is the store as well as the display. The worker keeps no database of its own.

| Tab | Contents |
|---|---|
| Transactions | `id`, `date`, `month`, `account`, `payee`, `amount` (negative = money out), `category`, `subcategory`, `status`, `confidence`, `transfer_id`, `notes`, `payee_raw`, `memo`, `source_file`, `imported_at`, `ai_category`, `rule_id` |
| Subscriptions | Recurring charges, with your keep/cancel decision and notes |
| Bills | Bills read from PDFs: provider, dates, amount due, usage, category, status (`unpaid`, `paid`, `nothing due`), date paid |
| Paystubs | Pay stubs: gross, taxes, deductions, net, year-to-date, line items, status (`not seen yet`, `deposited`) |
| Dashboard | Headline numbers, charts and tables built from the other tabs (see [Dashboard](#dashboard)) |
| Holdings | Each investment account's positions from its newest statement, with asset class |
| Investment activity | Buys, sells, income, contributions, withdrawals and fees, with how each counts (`flow`) |
| Net worth | Cash, investments, retirement, debts and net worth by month |
| Balance history | Every statement balance, per account and day |
| Budget | One row per spending category: target, this month, last month, 12-month average, suggested target, remaining, your share, national benchmark |
| Categories | Category, subcategory, kind (expense, income, transfer) |
| Rules | Pattern, match type, category, subcategory, amount limits, account |
| Accounts | Your name for the account, institution, type, last 4, balance and its date, key |
| Imports | One row per file: when, status, rows added, duplicates, message |
| Profiles | Spreadsheet layouts |

Columns are found by header name, never by position, so you can add your own columns or reorder them. Rows are
written with `USER_ENTERED`, so dates and numbers are real values; every text value goes through
`sheet.cell_value`, which prefixes anything starting with `=`, `+`, `-` or `@` so a payee name can never become a
formula. `ai_category` keeps the category the system chose, which is how corrections will be detected in Phase 2.

**Investment exports (CSV, XLSX, XLS).** Before looking for a bank layout, each table is checked for an
investment one by column names: *positions* (a symbol and a value, no date column) or *activity* (a date, an
action, a symbol or quantity, and an amount). Bank exports have no symbol or quantity column, so they're never
mistaken for these. Activity text is classified by keywords (bought, sold, dividend, reinvestment, fee,
contribution, transfer...); a reinvestment shown as a purchase is a trade, because its dividend row already counted
the income. The positions date comes from text around the table ("Date downloaded ..."), then the file name, then
the import day. These exports rarely name the firm, so their account (`source` = `export`) is matched to one already
in the Sheet by last 4 digits, as PDFs are.

## Investments and net worth

- **Holdings** keeps the newest statement's positions per account; an older statement doesn't replace them. The
  asset class is guessed from the security's type and name and can be changed; the choice follows the symbol.
- **Investment activity** rows have stable ids like transactions (`FITID` or a hash), so overlapping statements and
  exports don't double up. A PDF's period totals (`statement total`) are added only when no OFX or CSV activity
  covers that account and period.
- **Contributions and withdrawals** are paired with a bank transaction of equal and opposite amount in another
  account within 4 days; the bank row gets `Savings & investing` / `Retirement` or `Brokerage` (a transfer-kind
  category, so not spending) unless you've reviewed it.
- **Balance history** records every balance a statement shows (once per account and day). **Net worth** is rebuilt
  from it after each import: for each month end, each account's newest balance on or before that day plus its
  transactions since. Before the first statement, a cash or card account is worked back through its transactions,
  but not past its first one, and the month notes which accounts were estimated. Investment accounts move with the
  market, so they start at their first statement and are carried between statements. Accounts are grouped by their
  `type` in Accounts (cash, investments, retirement, debts); debts count as negative whatever sign the bank uses.

## Dashboard

The first tab, rebuilt at start and after each import (one values write and one batch of formatting requests):
tiles for net worth, cash, investments and debts (values from Net worth) and for this month's spending, budget
left, income and the 12-month savings rate (formulas); spending this month against targets (a `SORT(FILTER())` over
Budget); income and spending for 12 months (`SUMPRODUCT` over Transactions, leaving out transfer-kind categories);
net worth over time; value by asset class; accounts with balances; money in and out of investments by month
(`SUMIFS` over Investment activity); and counts that need attention (rows to review, unpaid bills, subscriptions).
Five charts sit above their tables. Formula columns are found from each tab's header row when the tab is built.
The tab's old charts, banding and merges are removed first, so it's always exactly what the code draws.

## Bills and pay stubs

`match.py` runs after every poll that imported a file, so it doesn't matter which arrives first. A bill is paid by
a money-out transaction of exactly the amount due, from 5 days before the bill date to 20 days after the due date;
a pay stub is matched by a deposit of exactly the net pay, from 3 days before to 5 days after the pay date. A
transaction can be claimed by one bill or pay stub only, and transfers are never matched. When several fit, one
whose payee shares a word with the provider or employer wins; with no shared word, only a lone candidate is taken.

A matched transaction with no category gets the bill's category, or Income / Paycheck. If its payee also names the
provider or employer, an exact rule for that payee is added (`created_by` = `bill` or `pay stub`), so the next
payment is categorized even without its bill. Rows you've marked `reviewed` are left alone.

## Duplicates and identity

Statements overlap, and the same file gets dropped twice, so every transaction has a stable id:

- With a bank transaction id (OFX `FITID`): a hash of the account key and that id.
- Without one: a hash of the account key, date, amount and payee, plus a counter for identical rows in the same
  file. Two identical coffees on one day stay two rows, and re-reading the same or an overlapping file produces
  the same ids.

The account key doesn't include your display name, so renaming an account doesn't change ids.

PDF statements have no bank transaction id, and the model names the bank in its own words, so they get two extra
steps. The account is matched by its last 4 digits to an account already in the Sheet (for an export, only to one
first seen in a PDF, recorded as `source` = `pdf` in Accounts). And transactions are matched across the two kinds
of source by account, amount and a date within 2 days, each existing row standing for one transaction. PDF rows'
ids start with `p` so a later export knows which rows to compare this way.

## Categorizing

1. **Clean the payee**: strip card-processor prefixes (`POS PURCHASE`, `SQ *` and so on), store and reference
   numbers, dates and masked card numbers, then title-case. `POS PURCHASE KROGER #0412` becomes `Kroger`.
2. **Rules**, most specific first: `exact`, then `starts with`, then `contains`, then `regex`; within a type, rules
   with amount or account limits beat those without, and longer patterns beat shorter ones. Amount limits compare
   the amount's size.
3. **No rule matched**: the row is marked `needs review`, and the LLM step picks it up (below).

## LLM and web research

`research.py` runs at the end of every poll, after imports and transfer pairing, over every row still marked
`needs review` with no category and no transfer. Rows are grouped by cleaned payee, so each merchant is handled
once however many transactions it has.

1. **Your LLM** (`llm.py`, any OpenAI-compatible server) gets merchant names in batches of 10, each with only
   "money in" or "money out", plus your Categories tab. It answers category, subcategory and a confidence from 0 to
   1 as JSON (a JSON schema where the server supports structured output; otherwise the reply is parsed and retried
   once). Answers outside your category list count as "not sure". At or above `llm_confidence` (0.75 by default)
   the category is applied, with `confidence` set to `llm 0.92` and `ai_category` recording it.
2. **Web research**, only if `searxng_url` is set and the model wasn't sure: the merchant name, with digits
   removed, is searched on a private SearxNG instance. Payees that may name a person or are money movement
   (Zelle, Venmo, Cash App, checks, transfers, deposits, payroll, ATM, fees and similar) are never searched. The
   model reads the top results and suggests a category with a one-sentence reason; up to 3 result links are kept
   as sources. At most `research_per_poll` merchants (20) are searched per poll.
3. **The Research tab** is both the review queue and the cache. Every merchant that wasn't applied in step 1 gets a
   row: suggestion, confidence, reason, sources, number of waiting transactions, and status `waiting for you`. A
   merchant with a row is never asked about or searched again, so research happens once per merchant.
4. **Your decision.** `accept` (after editing the suggested category if you like) saves an `exact` rule for the
   payee, created by `research`, and fills in the waiting transactions (`confidence` = `research`); later imports
   are matched by the rule. `reject` marks the row `rejected` and the merchant stays for you to categorize by hand.
   A suggested category that isn't in the Categories tab is flagged instead of applied.

Research suggestions are never applied without your `accept`, because a web page can be wrong or misleading. Web
text reaches the model only as data inside the prompt, and the only thing the model can do with it is pick one of
your categories.

If the LLM server or the search is unreachable, the step logs the error and tries again next poll; imports and
rules are unaffected. A large backfill is spread over polls (`llm_per_poll`, 200 merchants).

## Transfers

Moving money between your own accounts isn't spending. Two transactions are paired as a transfer when they're in
different accounts, have equal and opposite amounts, are at most 3 days apart, and at least one reads like a
transfer or payment (`TRANSFER`, `AUTOPAY`, `PAYMENT`, `THANK YOU` and similar). Both get category `Transfer` and a
shared `transfer_id`. Rows you've marked `reviewed` with another category are left alone, and two rows that were
both already in the Sheet are never re-paired.

## Budget and targets

Default categories follow the groups of the U.S. Bureau of Labor Statistics
[Consumer Expenditure Survey](https://www.bls.gov/news.release/cesan.htm), so your spending can be compared with
national averages, and the subcategories follow common budgeting apps.

Each Budget row is formulas over Transactions:

- `this_month`, `last_month`: spending in the category for those calendar months.
- `avg_12_months`: spending over the last 12 full months, divided by the number of months of data (at most 12), so
  a partial backfill still gives a sensible average.
- `suggested_target`: that average rounded up to $10.
- `remaining_this_month`, `your_share`: target minus this month; this category's share of your average spending.
- `national_avg_monthly`, `national_share`: the survey's 2025 average per household.

`set-targets` copies suggestions into blank targets once history is in.

## Subscriptions

`recurring.py` finds charges that repeat on a schedule, so services you've stopped using are easy to spot. After
any import that adds rows, the Subscriptions tab is rebuilt from every transaction in the Sheet:

1. Money-out transactions (not transfers) are grouped by cleaned payee, then split into groups of similar amounts
   (within 25%), so one payee can carry two subscriptions and a price rise stays in the same group.
2. A group is recurring when at least 75% of the gaps between charges fit one cadence: weekly, every 2 weeks,
   monthly, every 2 months, quarterly, every 6 months or yearly. Short cadences need 3 or more charges, longer ones 2.
3. Each row gets the typical (median) and latest amount, yearly cost, next expected charge, and flags: *new* (first
   charge within 90 days), *price increase* (latest at least 5% above the one before), *missed* (overdue past a grace
   period, so possibly cancelled) and *free trial converted* (a charge of $1 or less shortly before the first).
4. "Now" is the date of the newest transaction, not today, so a backfill of old statements isn't flagged as missed.

Your `decision` and `notes` are matched back by payee, cadence and amount when the tab is rebuilt. A row you decided
on that no longer appears stays, marked "no longer seen". Recurring bills such as utilities and insurance show up
too, with their category, so the tab can be filtered to true subscriptions.

## Google access

- **OAuth as the user**, with a "desktop app" client in your own Google Cloud project. A service account can't own
  files in a personal Drive and can't see files you upload without extra sharing.
- **Scopes**: Drive (to see and move files you upload), Sheets, Docs (Phase 4 summaries).
- **Sign-in** happens once with `auth`, by copy and paste: it prints Google's consent link, you approve in any
  browser, and paste back the address of the `localhost` page Google redirects to, which carries a one-time code
  (with PKCE). No port or tunnel to the host is needed. The refresh token is saved with owner-only permissions in
  the data volume.
- **Audience "Personal"** in the Google Auth Platform where offered: only the owner signs in, no verification, no
  token expiry. Otherwise "External" and published "In production"; in "Testing", Google expires refresh tokens
  after 7 days. It can stay unverified for personal use.
- **Sharing**: other household members get Editor access to the folder and the Sheet. They need no setup, and their
  edits count the same as yours.

## Deployment

One Docker image (Python 3.12 slim, uv, plus Tesseract and ocrmypdf for Phase 3), run with Docker Compose on any
always-on machine on your network:

- `restart: unless-stopped`; one long-running process polls every 5 minutes (configurable) and needs no cron.
- A `data/` volume holds `secrets/` (OAuth client and token) and `state/` (Sheet and folder ids, heartbeat). No
  financial data is stored there.
- Settings come from `.env` (see `.env.example`).
- The container healthcheck fails when no poll has succeeded for 30 minutes, so `docker ps` shows trouble such as
  an expired sign-in.
- The container runs as an unprivileged user and opens no ports, except during the one-time `auth`.

## Privacy and security

**In the app**

- Full account numbers are never stored or logged: only the last 4 digits (`models.mask_account`).
- Statements stay in your Drive and are read by the worker only. The LLM server gets merchant names and whether
  money went in or out, nothing more.
- Web research is off unless you set `searxng_url`. When on, the only thing that leaves your network is a
  merchant name with digits removed, sent by your own SearxNG to public search engines. Amounts, dates, account
  numbers and person-to-person payees are never searched.
- The worker appends rows and updates only its own columns; it never deletes your rows. Originals stay in
  `Processed/`, so any import can be traced back to its file.

**In this repository**, which is public:

- `scripts/privacy_scan.py` fails on statement files outside the test fixtures, Google credentials and tokens, API
  keys, email addresses, Social Security numbers, card numbers that pass the Luhn check, bank routing numbers that
  pass the ABA check, other long numbers, and words from a private denylist kept outside the repo (a repository
  secret in CI, a file in your home directory locally). Findings never print the matched value, because CI logs of
  a public repository are public.
- It runs in the pre-commit hook (`.githooks/`, with gitleaks too if installed) and in the Privacy scan workflow on
  every push and pull request, which also runs gitleaks over the history.
- Test fixtures are hand-written fakes.

## Design decisions

- **Sheets as the store.** Rows are easy to query, dedupe, chart and correct by hand, and the household already
  knows how to use a spreadsheet. The volume (a few thousand rows a year) is far below Sheets' limits.
- **Polling, not push notifications.** Drive change notifications need a public HTTPS endpoint; a 5-minute poll of
  one folder needs nothing reachable from outside and is far below API quotas.
- **Deterministic parsing first.** A model reading an OFX file could only lose precision. Code reads structured
  formats exactly; the model handles what code can't.
- **Profiles over per-bank code.** New banks need a row in a tab, not a code change.
- **Hold rather than guess.** Unclear signs, failed validation and unknown formats send a file to `Failed/` with a
  reason instead of importing something that's hard to undo.

## Roadmap

**Phase 2: local LLM.** Built so far: categorizing what rules don't cover, and web research for merchants the
model doesn't recognise ([above](#llm-and-web-research)). Still to come: learning from corrections, profiles for new
layouts, and roles for more models. The worker calls your LLM server through its OpenAI-compatible API
(`/v1/chat/completions`), configured by URL and optional API key. Models are chosen by role in settings, so
changing models is a configuration change:

| Role | Use |
|---|---|
| Fast model | Classify documents, categorize, propose profiles for new layouts, extract from PDFs |
| Strong model | Retry an extraction that failed validation; write monthly summaries |
| Vision model (optional) | Read scanned pages directly instead of OCR |
| Embedding model (optional) | Find past corrections similar to a new transaction |

Requests use temperature 0 and a JSON schema where the server supports structured output; otherwise the reply is
validated and retried once with the error. If the server is unreachable or busy, files wait in `New/` and rule-based
work continues. Corrections are detected by comparing `category` with `ai_category`: each becomes a rule for that
payee and joins the examples shown to the model.

**Phase 3: PDFs** (built). Statements, bills and pay stubs as described [above](#reading-each-format), with
[matching](#bills-and-pay-stubs) to payments and deposits.

**Phase 4: investments and reporting.** Built: holdings, investment activity, net worth over time and the dashboard
([above](#investments-and-net-worth)). Still to come: a monthly summary written as a Google Doc in `Summaries/`.

**Possible later: account aggregation.** A service such as Plaid could feed bank, card and investment transactions
directly, into the same pipeline from the dedupe step on. Each account would be set to one source, aggregator or
statements, with statements for aggregated accounts used only to check the numbers. Access tokens would be stored
only on the worker's host. Not planned, because it means a third party holds the connections to your accounts.

## Testing

```bash
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy src && python3 scripts/privacy_scan.py
```

Tests run the real pipeline against `MemoryDrive` and `MemorySheetStore` with fake statements in `tests/fixtures/`,
plus a fake Sheets client that checks the API calls `GoogleSheetStore` makes. No test calls Google.
