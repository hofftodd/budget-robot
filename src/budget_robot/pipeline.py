"""One pass over New/: read each statement, skip what's already in the Sheet, categorize, write, file it away."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from budget_robot import parsers
from budget_robot.categorize import STATUS_REVIEWED, Rule, categorize, clean_payee, to_decimal
from budget_robot.drive import Drive, DriveFile, Folders
from budget_robot.models import Statement, Transaction, assign_ids, mask_numbers
from budget_robot.parsers import ParseError, ofx, tabular
from budget_robot.recurring import find_recurring
from budget_robot.research import Assistant, AssistResult
from budget_robot.sheet import Book, Record, parse_sheet_date
from budget_robot.transfers import Candidate, pair_transfers

log = logging.getLogger(__name__)

TRANSFER_LOOKBACK_DAYS = 10


@dataclass
class FileResult:
    name: str
    status: str  # imported, duplicate file, failed, waiting
    rows_added: int = 0
    duplicates: int = 0
    message: str = ""


@dataclass
class RunResult:
    files: list[FileResult] = field(default_factory=list)
    assist: AssistResult | None = None

    @property
    def summary(self) -> str:
        if not self.files:
            text = "New/ is empty"
        else:
            added = sum(f.rows_added for f in self.files)
            failed = sum(f.status == "failed" for f in self.files)
            text = f"{len(self.files)} file(s), {added} transaction(s) added, {failed} failed"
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


class Pipeline:
    def __init__(
        self,
        drive: Drive,
        book: Book,
        folders: Folders,
        now: Callable[[], dt.datetime] = _now,
        assistant: Assistant | None = None,
    ) -> None:
        self.drive = drive
        self.book = book
        self.folders = folders
        self.now = now
        self.assistant = assistant
        self._waiting_noted: set[str] = set()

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
        files = self.drive.list_files(self.folders.new)
        if not files:
            return result

        imported = self.book.imported_checksums()
        rules = self.book.rules()
        profiles = self.book.profiles()
        accounts = self.book.accounts()
        existing_records = self.book.transactions()
        known_ids = {r.get("id") for r in existing_records if r.get("id")}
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
        if any(fr.rows_added for fr in result.files):
            self.refresh_subscriptions()
            self.book.restyle()  # new rows get the same formats and dropdowns
        return result

    def refresh_subscriptions(self) -> int:
        """Rebuild the Subscriptions tab from every transaction in the Sheet. Returns how many were found."""
        txns = [t for t in (_existing_transaction(r) for r in self.book.transactions()) if t is not None]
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
        if kind == "later":
            if f.id not in self._waiting_noted:
                self._waiting_noted.add(f.id)
                log.info("%s: PDF import arrives in Phase 3; leaving it in New/", f.name)
            return None
        if kind == "unknown":
            return self._fail(f, "Unsupported file type. Use OFX, QFX, QBO, CSV, XLSX, XLS (or PDF, coming soon).")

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

        try:
            data = self.drive.download(f)
            new_profile = None
            if kind == "ofx":
                statements = ofx.parse(data)
            else:
                res = tabular.parse(
                    data,
                    f.name if f.mime_type != "application/vnd.google-apps.spreadsheet" else f.name + ".xlsx",
                    profiles,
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

        new_txns, duplicates, notes, account_names = self._prepare(f, statements, accounts, known_ids, now)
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

    def _prepare(
        self,
        f: DriveFile,
        statements: list[Statement],
        accounts: dict[str, Record],
        known_ids: set[str],
        now: dt.datetime,
    ) -> tuple[list[Transaction], int, list[str], list[str]]:
        new_txns: list[Transaction] = []
        duplicates = 0
        notes: list[str] = []
        names: list[str] = []
        batch_ids: set[str] = set()
        for st in statements:
            notes.extend(st.notes)
            if not st.transactions and st.balance is None:
                continue
            rec = accounts.get(st.account.key)
            name = rec.get("account") if rec is not None and rec.get("account") else st.account.label
            names.append(name)
            self.book.upsert_account(st.account, name, st.balance, st.balance_date, now, accounts)
            for t in st.transactions:
                t.account = name
                t.account_key = t.account_key or st.account.key
            assign_ids(st.transactions)
            for t in st.transactions:
                if t.id in known_ids or t.id in batch_ids:
                    duplicates += 1
                    continue
                batch_ids.add(t.id)
                t.payee = clean_payee(t.payee_raw, t.memo)
                # After the id is set (from the original text), so ids stay stable.
                t.payee_raw, t.memo = mask_numbers(t.payee_raw), mask_numbers(t.memo)
                t.source_file = f.link or f.name
                new_txns.append(t)
        return new_txns, duplicates, notes, names
