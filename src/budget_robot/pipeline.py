"""One pass over New/: read each statement, skip what's already in the Sheet, categorize, write, file it away."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from budget_robot import parsers, payroll, schema
from budget_robot.categorize import STATUS_REVIEWED, Rule, categorize, clean_payee, to_decimal
from budget_robot.documents import STATEMENT_TOTAL, Document, DocumentReader
from budget_robot.drive import Drive, DriveFile, Folders
from budget_robot.llm import LLMError
from budget_robot.match import MatchResult, match_documents
from budget_robot.models import Account, Statement, Transaction, assign_activity_ids, assign_ids, mask_numbers
from budget_robot.parsers import ParseError, ofx, pdf, tabular
from budget_robot.recurring import find_recurring
from budget_robot.research import Assistant, AssistResult
from budget_robot.sheet import Book, Record, parse_sheet_date
from budget_robot.transfers import Candidate, pair_transfers

log = logging.getLogger(__name__)

TRANSFER_LOOKBACK_DAYS = 10
# A PDF statement and an OFX or CSV export of the same account have no shared transaction id, so rows are matched
# by account, amount and a date this close.
CROSS_SOURCE_DAYS = 2
# A PDF the LLM can't answer for (server down, no JSON) waits in New/; after this many polls it goes to Failed/.
PDF_LLM_TRIES = 3
PDF_SOURCE = "pdf"  # the Accounts tab's source for an account first seen in a PDF
EXPORT_SOURCE = "export"  # ... or in an investment export that doesn't name the firm
LOOSE_SOURCES = (PDF_SOURCE, EXPORT_SOURCE)  # accounts matched by last 4 alone


@dataclass
class FileResult:
    name: str
    status: str  # imported, duplicate file, failed, waiting (left in New/ for the next poll)
    rows_added: int = 0
    duplicates: int = 0
    message: str = ""


@dataclass
class RunResult:
    files: list[FileResult] = field(default_factory=list)
    assist: AssistResult | None = None
    matched: MatchResult | None = None
    deductions: int = 0  # rows added for insurance deducted from pay

    @property
    def summary(self) -> str:
        if not self.files:
            text = "New/ is empty"
        else:
            added = sum(f.rows_added for f in self.files)
            failed = sum(f.status == "failed" for f in self.files)
            text = f"{len(self.files)} file(s), {added} transaction(s) added, {failed} failed"
            waiting = sum(f.status == "waiting" for f in self.files)
            if waiting:
                text += f", {waiting} waiting for the LLM"
        m = self.matched
        if m is not None and (m.bills or m.paystubs):
            text += f"; matched {m.bills} bill(s) and {m.paystubs} pay stub(s) to transactions"
        if self.deductions:
            text += f"; {self.deductions} row(s) for insurance deducted from pay"
        a = self.assist
        if a is not None and (a.applied_by_llm or a.queued or a.accepted or a.errors):
            text += (
                f"; LLM categorized {a.applied_by_llm}, {a.researched} merchant(s) researched, "
                f"{a.queued} new in Research, {a.accepted} accepted ({a.filled} filled in)"
            )
            if a.errors:
                text += f", {len(a.errors)} error(s)"
        return text

    @property
    def changed(self) -> bool:
        a = self.assist
        return bool(self.files) or (a is not None and bool(a.applied_by_llm or a.queued or a.accepted or a.errors))


def _now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def _existing_transaction(rec: Record) -> Transaction | None:
    date = parse_sheet_date(rec.get("date"))
    amount = to_decimal(rec.get("amount"))
    if date is None or amount is None:
        return None
    return Transaction(
        date=date,
        amount=amount,
        payee_raw=rec.get("payee_raw"),
        account=rec.get("account"),
        memo=rec.get("memo"),
        id=rec.get("id"),
        payee=rec.get("payee"),
        category=rec.get("category"),
        subcategory=rec.get("subcategory"),
        status=rec.get("status"),
        confidence=rec.get("confidence"),
        transfer_id=rec.get("transfer_id"),
        rule_id=rec.get("rule_id"),
    )


def _same_kind(r: Record, kind: str, brokerage_too: bool) -> bool:
    """An account row from a statement (institution|type|last4) whose type is this one."""
    key = r.get("key")
    if key.count("|") != 2 or key.startswith("|"):
        return False
    have = r.get("type")
    return have == kind or (brokerage_too and kind == "Investment" and have == "Brokerage")


class Pipeline:
    def __init__(
        self,
        drive: Drive,
        book: Book,
        folders: Folders,
        now: Callable[[], dt.datetime] = _now,
        assistant: Assistant | None = None,
        reader: DocumentReader | None = None,
        ocr: pdf.Ocr | None = pdf.ocr_pdf,
    ) -> None:
        self.drive = drive
        self.book = book
        self.folders = folders
        self.now = now
        self.assistant = assistant
        self.reader = reader
        self.ocr = ocr
        self._waiting_noted: set[str] = set()
        self._llm_tries: dict[str, int] = {}
        self._activity: list[Record] = []

    def run_once(self) -> RunResult:
        result = self._import_new()
        if self.assistant is not None:
            # After imports, so new rows are included and transfers are already paired.
            result.assist = self.assistant.run()
            if result.assist.applied_by_llm or result.assist.filled:
                self.refresh_subscriptions()
        return result

    def _import_new(self) -> RunResult:
        result = RunResult()
        manual_changed = self._sync_manual_accounts()
        files = self.drive.list_files(self.folders.new)
        if not files:
            if manual_changed:
                self.refresh_reports(sync=False)  # a home value you typed in shows up without waiting for a file
            return result

        imported = self.book.imported_checksums()
        rules = self.book.rules()
        profiles = self.book.profiles()
        accounts = self.book.accounts()
        existing_records = self.book.transactions()
        known_ids = {r.get("id") for r in existing_records if r.get("id")}
        self._activity = self.book.activity()
        known_ids |= {r.get("id") for r in self._activity if r.get("id")}
        recent: list[Candidate] = []
        for rec in existing_records:
            t = _existing_transaction(rec)
            if t is not None:
                recent.append(Candidate(t, row=rec.row))

        for f in files:
            fr = self._process(f, imported, rules, profiles, accounts, known_ids, recent)
            if fr is not None:
                result.files.append(fr)
                log.info("%s: %s %s", f.name, fr.status, fr.message)
        if any(fr.status == "imported" for fr in result.files):
            # A bill can arrive before or after its payment, so look again whenever anything new came in.
            result.matched = match_documents(self.book)
            result.deductions = self.add_paystub_deductions()
        if any(fr.rows_added for fr in result.files) or (result.matched and result.matched.categorized):
            self.refresh_subscriptions()
        if manual_changed or any(fr.status == "imported" for fr in result.files):
            self.refresh_reports(sync=False)
        if any(fr.status == "imported" for fr in result.files):
            self.book.restyle()  # new rows get the same formats and dropdowns
        return result

    def _sync_manual_accounts(self) -> bool:
        now = self.now()
        try:
            return self.book.sync_manual_accounts(now.date(), now)
        except Exception:  # a value typed into Accounts must never stop an import
            log.warning("Couldn't read the accounts you added yourself", exc_info=True)
            return False

    def refresh_reports(self, sync: bool = True) -> None:
        """Tie investment contributions to bank transfers, then rebuild Net worth and the Dashboard."""
        if sync:
            self._sync_manual_accounts()
        try:
            self.book.supersede_statement_totals()
            self.book.match_investment_transfers()
            self.book.write_net_worth(self.now().date())
            self.book.write_dashboard(self.now())
        except Exception:  # a report must never stop an import
            log.warning("Couldn't rebuild Net worth or the Dashboard", exc_info=True)

    def add_paystub_deductions(self) -> int:
        """Add pay stubs' insurance deductions as spending (see payroll.py). Returns how many rows were added."""
        try:
            existing = {
                r.get("id"): (r.row, to_decimal(r.get("amount"))) for r in self.book.transactions() if r.get("id")
            }
            p = payroll.plan(
                self.book.store.read(schema.PAYSTUBS),
                self.book.rules(),
                self.book.categories(),
                {tid: amount for tid, (_, amount) in existing.items()},
            )
            self.book.add_transactions(p.new, self.now())
            self.book.store.update(
                schema.TRANSACTIONS, [(existing[tid][0], {"amount": amount}) for tid, amount in p.withheld_updates]
            )
        except Exception:  # pay stub extras must never stop an import
            log.warning("Couldn't add insurance deductions from pay stubs", exc_info=True)
            return 0
        if p.new:
            log.info("Added %d row(s) for insurance deducted from pay", len(p.new))
        return len(p.new)

    def refresh_subscriptions(self) -> int:
        """Rebuild the Subscriptions tab from every transaction in the Sheet. Returns how many were found."""
        txns = [
            t
            for t in (_existing_transaction(r) for r in self.book.transactions())
            if t is not None and t.account != payroll.PAYROLL_ACCOUNT  # premiums from pay aren't subscriptions
        ]
        found = find_recurring(txns)
        self.book.write_subscriptions(found)
        return len(found)

    # ------------------------------------------------------------------------------------------------

    def _fail(self, f: DriveFile, message: str) -> FileResult:
        now = self.now()
        self.drive.move(f, self.folders.new, self.folders.failed, note=f"Budget Robot couldn't import this: {message}")
        self.book.log_import(now=now, file_name=f.name, status="failed", message=message, file_id=f.id, md5=f.md5)
        return FileResult(f.name, "failed", message=message)

    def _process(
        self,
        f: DriveFile,
        imported: set[str],
        rules: list[Rule],
        profiles: dict[str, tabular.Profile],
        accounts: dict[str, Record],
        known_ids: set[str],
        recent: list[Candidate],
    ) -> FileResult | None:
        kind = parsers.kind_of(f.name, f.mime_type)
        if kind == "pdf" and self.reader is None:
            if f.id not in self._waiting_noted:
                self._waiting_noted.add(f.id)
                log.info("%s: reading PDFs needs an LLM server (BUDGET_ROBOT_LLM_URL); leaving it in New/", f.name)
            return None
        if kind == "unknown":
            return self._fail(f, "Unsupported file type. Use OFX, QFX, QBO, CSV, XLSX, XLS or PDF.")

        now = self.now()
        year_folder = self.drive.subfolder(self.folders.processed, str(now.year))
        if f.md5 and f.md5 in imported:
            self.drive.move(f, self.folders.new, year_folder, note="Already imported earlier; nothing added.")
            self.book.log_import(
                now=now,
                file_name=f.name,
                status="duplicate file",
                message="Same file was imported before",
                file_id=f.id,
                md5=f.md5,
            )
            return FileResult(f.name, "duplicate file")

        document: Document | None = None
        try:
            data = self.drive.download(f)
            new_profile = None
            if kind == "pdf":
                document = self._read_pdf(f, data)
                if document is None:
                    tries = self._llm_tries.get(f.id, 0)
                    return FileResult(f.name, "waiting", message=f"LLM unavailable (try {tries} of {PDF_LLM_TRIES})")
                statements = document.statements
            elif kind == "ofx":
                statements = ofx.parse(data)
            else:
                res = tabular.parse(
                    data,
                    f.name if f.mime_type != "application/vnd.google-apps.spreadsheet" else f.name + ".xlsx",
                    profiles,
                    today=now.date(),
                )
                statements = res.statements
                if res.new_profile:
                    new_profile = res.profile
        except tabular.SignCheckNeeded as e:
            if e.profile.fingerprint not in profiles:
                e.profile.negate_confirmed = False
                self.book.add_profile(e.profile, negate_unknown=True)
                profiles[e.profile.fingerprint] = e.profile
            return self._fail(f, str(e))
        except ParseError as e:
            return self._fail(f, str(e))
        except Exception as e:
            log.exception("%s: unexpected error", f.name)
            return self._fail(f, f"Unexpected error: {e}")

        if new_profile is not None:
            self.book.add_profile(new_profile)
            profiles[new_profile.fingerprint] = new_profile

        if document is not None and (document.bill is not None or document.paystub is not None):
            return self._file_document(f, document, imported, year_folder, now, accounts)

        new_txns, duplicates, notes, account_names = self._prepare(f, statements, accounts, known_ids, recent, now)
        if document is not None and document.summary:
            notes.append(document.summary)
        categorize(new_txns, rules)

        candidates = [Candidate(t) for t in new_txns]
        cutoff = min((t.date for t in new_txns), default=now.date()) - dt.timedelta(days=TRANSFER_LOOKBACK_DAYS)
        window = [c for c in recent if c.txn.date >= cutoff and c.txn.status != STATUS_REVIEWED]
        changed = pair_transfers(candidates + window)

        first_row = self.book.add_transactions(new_txns, now)
        self.book.update_transactions([(c.row, c.txn) for c in changed if c.row is not None])
        for c in changed:
            c.changed = False
        for i, c in enumerate(candidates):
            known_ids.add(c.txn.id)
            c.row = first_row + i if first_row else None
            c.changed = False
        recent.extend(candidates)

        message = " ".join(notes)
        self.book.log_import(
            now=now,
            file_name=f.name,
            status="imported",
            rows_added=len(new_txns),
            duplicates=duplicates,
            accounts=", ".join(account_names),
            message=message,
            file_id=f.id,
            md5=f.md5,
        )
        imported.add(f.md5)
        self.drive.move(
            f,
            self.folders.new,
            year_folder,
            note=f"Imported {now:%Y-%m-%d %H:%M}: {len(new_txns)} added, {duplicates} already there.",
        )
        return FileResult(f.name, "imported", len(new_txns), duplicates, message)

    def _read_pdf(self, f: DriveFile, data: bytes) -> Document | None:
        """The document, or None if the LLM couldn't answer this time. Raises ParseError when it can't be read."""
        assert self.reader is not None
        pages = pdf.extract_pages(data, self.ocr)
        try:
            document = self.reader.read(pages)
        except LLMError as e:
            tries = self._llm_tries.get(f.id, 0) + 1
            self._llm_tries[f.id] = tries
            if tries >= PDF_LLM_TRIES:
                self._llm_tries.pop(f.id, None)
                raise ParseError(f"The LLM couldn't read this PDF ({e}). Move it back to New/ to try again.") from e
            log.warning("%s: %s; leaving it in New/ for the next poll", f.name, e)
            return None
        self._llm_tries.pop(f.id, None)
        return document

    def _file_document(
        self,
        f: DriveFile,
        document: Document,
        imported: set[str],
        year_folder: str,
        now: dt.datetime,
        accounts: dict[str, Record],
    ) -> FileResult:
        """Add a bill or pay stub to its tab (unless it's there already), log it and file the PDF away."""
        key = document.bill.key if document.bill is not None else document.paystub.key  # type: ignore[union-attr]
        source = f.link or f.name
        if key in self.book.document_keys():
            status, message = "imported", "Already in the Sheet; nothing added. " + document.summary
        elif document.bill is not None:
            self.book.add_bill(document.bill, source, now)
            status, message = "imported", document.summary
        else:
            assert document.paystub is not None
            self.book.add_paystub(document.paystub, source, now)
            status, message = "imported", document.summary
        bill = document.bill
        day = (bill.period_end or bill.bill_date or bill.due_date) if bill is not None else None
        if bill is not None and bill.loan_balance is not None and day is not None:
            # A mortgage or loan statement also says what's still owed: keep it in Accounts, so it counts as a debt.
            account = Account(institution=bill.provider, last4=bill.last4, type=bill.loan_type)
            rec = accounts.get(account.key)
            name = rec.get("account") if rec is not None and rec.get("account") else account.label
            self.book.upsert_account(account, name, bill.loan_balance, day, now, accounts, PDF_SOURCE)
            self.book.add_balance(account.key, name, bill.loan_balance, day, PDF_SOURCE)
            message += f" {bill.loan_type} balance {bill.loan_balance:,.2f}."
        self.book.log_import(now=now, file_name=f.name, status=status, message=message, file_id=f.id, md5=f.md5)
        imported.add(f.md5)
        self.drive.move(f, self.folders.new, year_folder, note=f"Imported {now:%Y-%m-%d %H:%M}: {message}")
        return FileResult(f.name, status, message=message)

    @staticmethod
    def _same_account(account: Account, loose: bool, accounts: dict[str, Record]) -> Account:
        """The LLM names the bank in its own words, so a PDF's account and an export's can differ only by that.
        Investment CSV exports often don't name the firm at all.

        Such a statement (loose) reuses the one account in the Sheet with the same last 4; any other statement
        reuses one that was added from one of them.
        """
        if account.key in accounts:
            return account
        same = [
            r
            for r in accounts.values()
            if account.last4
            and r.get("last4") == account.last4
            and r.get("key").count("|") == 2
            and (loose or r.get("source") in LOOSE_SOURCES)
        ]
        if not same and loose and account.last4:
            # A statement that showed no account number (a 401(k) read from a PDF, say): the one account of the
            # same type without last 4 digits.
            same = [r for r in accounts.values() if not r.get("last4") and _same_kind(r, account.type, False)]
        elif not same and loose and account.type != "Savings":
            # An export that names accounts only in words ("Roth IRA", "Joint Automated Investing"): the one
            # account in the Sheet of that kind.
            same = [r for r in accounts.values() if _same_kind(r, account.type, True)]
        if len(same) != 1:
            return account
        institution, type_, last4 = same[0].get("key").split("|")
        return Account(institution=institution, type=type_, last4=last4)

    def _prepare(
        self,
        f: DriveFile,
        statements: list[Statement],
        accounts: dict[str, Record],
        known_ids: set[str],
        recent: list[Candidate],
        now: dt.datetime,
    ) -> tuple[list[Transaction], int, list[str], list[str]]:
        new_txns: list[Transaction] = []
        duplicates = 0
        notes: list[str] = []
        names: list[str] = []
        batch_ids: set[str] = set()
        activity_added = holdings_written = 0
        for st in statements:
            notes.extend(st.notes)
            if not st.transactions and st.balance is None and not st.activity and not st.holdings:
                continue
            st.account = self._same_account(st.account, st.from_pdf or st.match_by_last4, accounts)
            rec = accounts.get(st.account.key)
            name = rec.get("account") if rec is not None and rec.get("account") else st.account.label
            names.append(name)
            source = PDF_SOURCE if st.from_pdf else EXPORT_SOURCE if st.match_by_last4 else "statements"
            self.book.upsert_account(st.account, name, st.balance, st.balance_date, now, accounts, source)
            if st.balance is not None and st.balance_date is not None:
                self.book.add_balance(st.account.key, name, st.balance, st.balance_date, source)
            if st.opening_balance is not None and st.opening_date is not None:
                self.book.add_balance(st.account.key, name, st.opening_balance, st.opening_date, source)
            if (
                st.holdings
                and st.holdings_date is not None
                and self.book.write_holdings(st.account.key, name, st.holdings, st.holdings_date, f.link or f.name)
            ):
                holdings_written += len(st.holdings)
            if st.activity:
                added, skipped = self._add_activity(f, st, name, known_ids, now)
                activity_added += added
                duplicates += skipped
            for t in st.transactions:
                t.account = name
                t.account_key = t.account_key or st.account.key
            assign_ids(st.transactions)
            if st.from_pdf:
                for t in st.transactions:
                    t.id = "p" + t.id[1:]  # so a later OFX or CSV import knows to look for it by date and amount
            # Rows keep the account name they were imported with, so the generated name counts too.
            others = self._cross_source({name, st.account.label}, st.from_pdf, recent)
            for t in st.transactions:
                if t.id in known_ids or t.id in batch_ids:
                    duplicates += 1
                    continue
                if self._take_cross_source(t, others):
                    duplicates += 1
                    continue
                batch_ids.add(t.id)
                t.payee = clean_payee(t.payee_raw, t.memo)
                # After the id is set (from the original text), so ids stay stable.
                t.payee_raw, t.memo = mask_numbers(t.payee_raw), mask_numbers(t.memo)
                t.source_file = f.link or f.name
                new_txns.append(t)
        if activity_added:
            notes.append(f"{activity_added} investment activity row(s) added.")
        if holdings_written:
            notes.append(f"{holdings_written} holding(s) updated.")
        return new_txns, duplicates, notes, names

    def _add_activity(
        self, f: DriveFile, st: Statement, name: str, known_ids: set[str], now: dt.datetime
    ) -> tuple[int, int]:
        """Add a statement's investment activity that isn't in the Sheet yet. Returns (added, duplicates)."""
        for a in st.activity:
            a.account, a.account_key = name, st.account.key
        assign_activity_ids(st.activity)
        items = st.activity
        if all(a.action == STATEMENT_TOTAL for a in items) and st.start and st.end:
            # A PDF's period totals stand in only when no export has given the activity itself.
            start, end = st.start, st.end
            covered = any(
                r.get("account") == name
                and r.get("action") != STATEMENT_TOTAL
                and (d := parse_sheet_date(r.get("date"))) is not None
                and start <= d <= end
                for r in self._activity
            )
            if covered:
                return 0, 0
        fresh = [a for a in items if a.id not in known_ids]
        known_ids.update(a.id for a in fresh)
        self.book.add_activity(fresh, f.link or f.name, now)
        return len(fresh), len(items) - len(fresh)

    @staticmethod
    def _cross_source(names: set[str], from_pdf: bool, recent: list[Candidate]) -> list[Transaction]:
        """Rows already in this account from the other kind of source: everything for a PDF, PDF rows otherwise."""
        return [
            c.txn
            for c in recent
            if c.row is not None and c.txn.account in names and (from_pdf or c.txn.id.startswith("p"))
        ]

    @staticmethod
    def _take_cross_source(t: Transaction, others: list[Transaction]) -> bool:
        for i, o in enumerate(others):
            if o.amount == t.amount and abs((o.date - t.date).days) <= CROSS_SOURCE_DAYS:
                del others[i]  # each existing row stands for one transaction
                return True
        return False
