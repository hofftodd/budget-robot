"""Command line: `budget-robot auth | init | run-once | serve | healthcheck`."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from types import FrameType

from budget_robot.config import Settings

log = logging.getLogger("budget_robot")


def _connect(settings: Settings, create_sheet: bool = False):  # type: ignore[no-untyped-def]
    from budget_robot.drive import GoogleDrive
    from budget_robot.google_auth import services
    from budget_robot.pipeline import Pipeline
    from budget_robot.sheet import Book, GoogleSheetStore

    drive_api, sheets_api = services(settings.token_file)
    drive = GoogleDrive(drive_api)
    folders = drive.ensure_folders(settings.drive_folder_name, settings.drive_folder_id)
    ids = settings.load_ids()
    sheet_id = settings.sheet_id or ids.get("sheet_id", "")
    if not sheet_id:
        if not create_sheet:
            raise SystemExit("No Sheet yet: run `budget-robot init` first.")
        sheet_id = drive.create_sheet("Budget Robot", folders.root)
        log.info("Created the Budget Sheet: https://docs.google.com/spreadsheets/d/%s", sheet_id)
    ids.update({"sheet_id": sheet_id, "root_folder": folders.root, "new_folder": folders.new})
    settings.save_ids(ids)
    book = Book(GoogleSheetStore(sheets_api, sheet_id))
    added = book.ensure_template()
    if added:
        log.info("Added tabs: %s", ", ".join(added))
        _drop_default_tab(sheets_api, sheet_id)
    relabeled = book.relabel_headers()
    if relabeled:
        log.info("Renamed headers to plain text in: %s", ", ".join(relabeled))
    book.refresh_budget_formulas()
    redacted = book.redact_numbers()
    if redacted:
        log.info("Masked long numbers in %d transaction(s)", redacted)
    recleaned = book.reclean_payees()
    if recleaned:
        log.info("Tidied the payee name on %d transaction(s)", recleaned)
    pipeline = Pipeline(drive, book, folders, assistant=_assistant(settings, book), reader=_reader(settings, book))
    pipeline.add_paystub_deductions()  # pay stubs imported before this existed, or since a Rules change
    pipeline.refresh_reports()  # Net worth and the Dashboard, so changes to how they're built show at once
    book.restyle()  # after the reports, so a column they just added gets its format
    return pipeline, sheet_id, folders


def _assistant(settings: Settings, book):  # type: ignore[no-untyped-def]
    """The LLM (and web research) step, if an LLM server is configured."""
    from budget_robot.llm import LLM
    from budget_robot.research import Assistant, SearxNG

    if not settings.llm_url:
        return None
    llm = LLM(
        settings.llm_url,
        settings.llm_api_key,
        settings.llm_model,
        settings.llm_timeout_seconds,
        settings.llm_max_tokens,
    )
    search = SearxNG(settings.searxng_url) if settings.searxng_url else None
    log.info("LLM categorizing on%s", ", with web research" if search else "")
    return Assistant(
        book,
        llm,
        search,
        min_confidence=settings.llm_confidence,
        llm_per_poll=settings.llm_per_poll,
        research_per_poll=settings.research_per_poll,
        progress=lambda: _heartbeat(settings),
    )


def _reader(settings: Settings, book):  # type: ignore[no-untyped-def]
    """The PDF reader, if an LLM server is configured."""
    from budget_robot.documents import DocumentReader
    from budget_robot.llm import LLM

    if not settings.llm_url:
        log.info("No LLM server set: PDFs wait in New/")
        return None

    def llm(model: str) -> LLM:
        return LLM(
            settings.llm_url,
            settings.llm_api_key,
            model,
            settings.llm_pdf_timeout_seconds,
            settings.llm_pdf_max_tokens,
        )

    main = llm(settings.llm_pdf_model or settings.llm_model)
    retry = llm(settings.llm_retry_model) if settings.llm_retry_model else main
    return DocumentReader(
        main,
        retry,
        categories=book.categories,
        chunk_chars=settings.pdf_chunk_chars,
        progress=lambda: _heartbeat(settings),
    )


def _drop_default_tab(sheets_api, sheet_id: str) -> None:  # type: ignore[no-untyped-def]
    """A new Sheet starts with an empty "Sheet1"; remove it once our tabs exist."""
    meta = sheets_api.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties").execute()
    for s in meta.get("sheets", []):
        props = s["properties"]
        if props["title"] in ("Sheet1", "Feuille 1", "Hoja 1") and len(meta["sheets"]) > 1:
            sheets_api.spreadsheets().batchUpdate(
                spreadsheetId=sheet_id, body={"requests": [{"deleteSheet": {"sheetId": props["sheetId"]}}]}
            ).execute()


def cmd_auth(settings: Settings) -> int:
    from budget_robot.google_auth import sign_in

    sign_in(
        settings.client_secret_file,
        settings.token_file,
        settings.auth_port,
        settings.google_client_id,
        settings.google_client_secret,
    )
    print(f"Signed in. Token saved to {settings.token_file}.")
    return 0


def cmd_init(settings: Settings) -> int:
    _, sheet_id, folders = _connect(settings, create_sheet=True)
    print(f"Sheet:  https://docs.google.com/spreadsheets/d/{sheet_id}")
    print(f"Folder: https://drive.google.com/drive/folders/{folders.root}")
    print("Share both with anyone else who should use them (Share > Editor).")
    return 0


def cmd_run_once(settings: Settings) -> int:
    pipeline, _, _ = _connect(settings)
    result = pipeline.run_once()
    print(result.summary)
    _heartbeat(settings)
    return 1 if any(f.status == "failed" for f in result.files) else 0


def _heartbeat(settings: Settings) -> None:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    settings.heartbeat_file.write_text(str(int(time.time())))


def cmd_serve(settings: Settings) -> int:
    stop = threading.Event()

    def _stop(signum: int, _frame: FrameType | None) -> None:
        log.info("Stopping (signal %d)", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    pipeline = None
    delay = settings.poll_minutes * 60
    while not stop.is_set():
        try:
            if pipeline is None:
                pipeline, sheet_id, _ = _connect(settings)
                log.info("Watching New/ every %.0f min; Sheet %s", settings.poll_minutes, sheet_id)
            result = pipeline.run_once()
            if result.changed:
                log.info("Poll: %s", result.summary)
            _heartbeat(settings)
        except SystemExit:
            raise
        except Exception:
            log.exception("Poll failed; retrying in %.0f min", settings.poll_minutes)
            pipeline = None
        stop.wait(delay)
    return 0


def cmd_healthcheck(settings: Settings) -> int:
    limit = max(30 * 60, settings.poll_minutes * 60 * 3)
    try:
        age = time.time() - int(settings.heartbeat_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        print("no successful poll yet")
        return 1
    print(f"last poll or LLM progress {age / 60:.1f} min ago")
    return 0 if age <= limit else 1


def cmd_set_targets(settings: Settings) -> int:
    pipeline, _, _ = _connect(settings)
    done = pipeline.book.fill_targets(overwrite="--overwrite" in sys.argv)
    for category, amount in done:
        print(f"{category}: {amount:,.0f} a month")
    print(f"Set {len(done)} target(s) from your 12-month averages." if done else "No blank targets with history yet.")
    return 0


def cmd_retry_research(settings: Settings) -> int:
    pipeline, _, _ = _connect(settings)
    n = pipeline.book.clear_unanswered_research()
    print(f"Cleared {n} Research row(s) with no suggestion; they'll be asked about again at the next poll.")
    return 0


def cmd_subscriptions(settings: Settings) -> int:
    pipeline, _, _ = _connect(settings)
    print(f"Found {pipeline.refresh_subscriptions()} recurring charge(s); see the Subscriptions tab.")
    return 0


def cmd_dashboard(settings: Settings) -> int:
    _connect(settings)  # rebuilds Net worth and the Dashboard
    print("Rebuilt the Net worth and Dashboard tabs.")
    return 0


COMMANDS = {
    "auth": (cmd_auth, "sign in to Google once"),
    "init": (cmd_init, "create the Drive folders and the Sheet"),
    "run-once": (cmd_run_once, "import what's in New/ now"),
    "serve": (cmd_serve, "keep watching New/"),
    "subscriptions": (cmd_subscriptions, "rebuild the Subscriptions tab now"),
    "retry-research": (cmd_retry_research, "ask again about Research rows that got no suggestion"),
    "dashboard": (cmd_dashboard, "rebuild the Net worth and Dashboard tabs now"),
    "set-targets": (cmd_set_targets, "fill blank Budget targets from 12-month averages (--overwrite: all)"),
    "healthcheck": (cmd_healthcheck, "exit 0 if a poll succeeded recently"),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="budget-robot", description="Statements in Drive -> Budget Sheet.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        if name == "set-targets":
            p.add_argument("--overwrite", action="store_true", help="replace targets you've already set")
    args = parser.parse_args(argv)
    settings = Settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)
    func, _ = COMMANDS[args.command]
    try:
        return func(settings)
    except Exception as e:
        from budget_robot.google_auth import NotSignedIn

        if isinstance(e, NotSignedIn):
            print(e, file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
