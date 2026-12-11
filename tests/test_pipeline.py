import datetime as dt

import pytest

from budget_robot import schema
from budget_robot.drive import MemoryDrive
from budget_robot.pipeline import Pipeline
from budget_robot.sheet import Book, MemorySheetStore

NOW = dt.datetime(2026, 12, 9, 12, 0)


@pytest.fixture
def env():
    drive = MemoryDrive()
    folders = drive.ensure_folders("Budget Robot")
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    return drive, folders, store, book, Pipeline(drive, book, folders, now=lambda: NOW)


def rows(store, tab):
    return [r.values for r in store.read(tab)]


def test_template(env):
    _, _, store, book, _ = env
    assert store.tab_names() == schema.TAB_ORDER
    budget = rows(store, schema.BUDGET)
    assert budget[0]["category"] == "Housing"
    assert budget[0]["this_month"].startswith("=-SUMIFS(Transactions!$F:$F,Transactions!$G:$G,$A2,")
    assert book.ensure_template() == []  # idempotent


def test_import_categorize_transfer_and_file_away(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    store.append(
        schema.RULES,
        [{"id": "r1", "pattern": "KROGER", "match_type": "contains", "category": "Food", "subcategory": "Groceries"}],
    )
    drive.put(folders.new, "checking.qfx", fixture_bytes("checking.qfx"))
    drive.put(folders.new, "card.ofx", fixture_bytes("card.ofx"))

    result = pipeline.run_once()

    assert [(f.status, f.rows_added) for f in result.files] == [("imported", 4), ("imported", 2)]
    txns = rows(store, schema.TRANSACTIONS)
    by_payee = {t["payee"]: t for t in txns}
    assert by_payee["Kroger"]["category"] == "Food"
    assert by_payee["Kroger"]["status"] == "auto"
    assert by_payee["Kroger"]["month"] == "2026-11"
    assert by_payee["Example Electric Co"]["status"] == "needs review"
    # The checking transfer and the card payment were paired, the second one in a later file.
    out = by_payee["Online Transfer To Card"]
    pay = by_payee["Automatic Payment"]
    assert out["category"] == pay["category"] == "Transfer"
    assert out["transfer_id"] == pay["transfer_id"] != ""

    accounts = rows(store, schema.ACCOUNTS)
    assert {a["account"] for a in accounts} == {"Example Bank Checking ••6789", "Example Card Co Credit card ••9876"}
    assert drive.list_files(folders.new) == []
    assert len(drive.list_files(drive.subfolder(folders.processed, "2026"))) == 2
    assert [i["status"] for i in rows(store, schema.IMPORTS)] == ["imported", "imported"]


def test_same_file_twice_and_overlap(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    data = fixture_bytes("checking.qfx")
    drive.put(folders.new, "a.qfx", data)
    pipeline.run_once()
    drive.put(folders.new, "a-again.qfx", data)
    drive.put(folders.new, "overlap.qfx", data + b"\n")  # different checksum, same transactions
    result = pipeline.run_once()
    assert [(f.status, f.rows_added, f.duplicates) for f in result.files] == [
        ("duplicate file", 0, 0),
        ("imported", 0, 4),
    ]
    assert len(rows(store, schema.TRANSACTIONS)) == 4


def test_renamed_account_keeps_its_name_and_ids(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "a.qfx", fixture_bytes("checking.qfx"))
    pipeline.run_once()
    acct = store.read(schema.ACCOUNTS)[0]
    store.update(schema.ACCOUNTS, [(acct.row, {"account": "Joint checking"})])
    drive.put(folders.new, "b.qfx", fixture_bytes("checking.qfx") + b" ")
    result = pipeline.run_once()
    assert result.files[0].duplicates == 4


def test_failures_and_waiting(env, fixture_bytes):
    drive, folders, _store, _, pipeline = env
    drive.put(folders.new, "notes.txt", b"hello")
    drive.put(folders.new, "statement.pdf", b"%PDF-1.7")
    drive.put(folders.new, "broken.csv", b"foo,bar\n1,2\n")
    result = pipeline.run_once()
    assert [f.status for f in result.files] == ["failed", "failed"]
    assert [f.name for f in drive.list_files(folders.new)] == ["statement.pdf"]
    failed = drive.list_files(folders.failed)
    assert len(failed) == 2
    assert "Unsupported file type" in drive.notes[failed[0].id]


def test_sign_check_then_confirm(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    f = drive.put(folders.new, "card.csv", fixture_bytes("card_positive.csv"))
    result = pipeline.run_once()
    assert result.files[0].status == "failed"
    [profile] = store.read(schema.PROFILES)
    assert profile.get("negate") == ""

    # Moving it back without answering fails again.
    drive.move(f, folders.failed, folders.new)
    assert Pipeline(drive, pipeline.book, folders, now=lambda: NOW).run_once().files[0].status == "failed"
    assert len(store.read(schema.PROFILES)) == 1

    store.update(schema.PROFILES, [(profile.row, {"negate": True, "account": "Visa"})])
    drive.move(f, folders.failed, folders.new)
    result = Pipeline(drive, pipeline.book, folders, now=lambda: NOW).run_once()
    assert result.files[0].rows_added == 5
    txns = rows(store, schema.TRANSACTIONS)
    assert txns[0]["amount"] == "-15.49"
    assert {t["account"] for t in txns} == {"Visa"}


def test_text_cannot_become_a_formula(env, fixture_bytes):
    drive, folders, store, _, pipeline = env
    drive.put(folders.new, "export.xls", fixture_bytes("bank_export.xls"))
    pipeline.run_once()
    col = schema.TABS[schema.TRANSACTIONS].index("payee_raw")
    raw_cells = [row[col] for row in store.tabs[schema.TRANSACTIONS][1:]]
    assert '\'=HYPERLINK("http://evil")' in raw_cells


def test_budget_rows_have_benchmarks(env):
    _, _, store, _, _ = env
    budget = {r["category"]: r for r in rows(store, schema.BUDGET)}
    assert budget["Food"]["national_avg_monthly"] == "939"
    assert budget["Travel"]["national_avg_monthly"] == ""
    assert "Income" not in budget and "Transfer" not in budget
    assert budget["Housing"]["suggested_target"] == '=IF($E2<=0,"",CEILING($E2,10))'


def test_fill_targets(env):
    _, _, store, book, _ = env
    recs = store.read(schema.BUDGET)
    food = next(r for r in recs if r.get("category") == "Food")
    travel = next(r for r in recs if r.get("category") == "Travel")
    housing = next(r for r in recs if r.get("category") == "Housing")
    # Stand in for what Sheets computes: suggestions from history.
    store.update(
        schema.BUDGET,
        [
            (food.row, {"suggested_target": 870}),
            (travel.row, {"suggested_target": 300}),
            (housing.row, {"suggested_target": 2000, "monthly_target": 1900}),
        ],
    )
    assert sorted(book.fill_targets()) == [("Food", 870), ("Travel", 300)]
    assert book.fill_targets(overwrite=True) == [("Housing", 2000), ("Food", 870), ("Travel", 300)]


def test_subscriptions_refresh_after_import(env):
    drive, folders, store, _, pipeline = env
    lines = ["Date,Description,Amount"]
    for month in range(1, 7):
        lines.append(f"2026-{month:02d}-05,STREAMFLIX.COM,-15.49")
        for day in (3, 11 + month, 24):
            lines.append(f"2026-{month:02d}-{day:02d},GROCERY MART,-{50 + month + day}.00")
    drive.put(folders.new, "card.csv", "\n".join(lines).encode())
    pipeline.run_once()
    subs = rows(store, schema.SUBSCRIPTIONS)
    assert [(s["payee"], s["cadence"]) for s in subs] == [("streamflix.com", "monthly")]


def test_headers_read_as_plain_text_and_old_ones_are_renamed():
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    assert store.header_cells(schema.BUDGET)[:3] == ["Category", "Monthly target", "This month"]
    assert "_" not in "".join(c for t in schema.TAB_ORDER for c in store.header_cells(t))
    assert store.headers(schema.BUDGET)[1] == "monthly_target"

    # A Sheet from an earlier version, with one column of your own.
    store.set_header_cells(schema.RULES, [*schema.TABS[schema.RULES], "my notes"])
    assert book.relabel_headers() == [schema.RULES]
    assert store.header_cells(schema.RULES)[-2:] == ["Notes", "my notes"]
    assert book.relabel_headers() == []


def test_reclean_payees_skips_reviewed_rows_and_prunes_research():
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    store.append(
        schema.TRANSACTIONS,
        [
            {"id": "a", "payee": "Dollar Stop 6147 S", "payee_raw": "DOLLAR STOP 6147 S HWY", "status": "needs review"},
            {"id": "b", "payee": "My Name", "payee_raw": "DOLLAR STOP 6147 S HWY", "status": "reviewed"},
        ],
    )
    store.append(
        schema.RESEARCH,
        [
            {"payee": "Dollar Stop 6147 S", "status": "waiting for you", "key": "DOLLAR STOP 6147 S"},
            {"payee": "Kept", "status": "waiting for you", "decision": "accept", "key": "KEPT"},
        ],
    )
    assert book.reclean_payees() == 1
    assert [r["payee"] for r in rows(store, schema.TRANSACTIONS)] == ["Dollar Stop", "My Name"]
    assert [r["key"] for r in rows(store, schema.RESEARCH)] == ["KEPT"]
    assert book.reclean_payees() == 0
