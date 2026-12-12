import datetime as dt
import json

import pytest

from budget_robot import schema
from budget_robot.llm import LLMError, parse_json
from budget_robot.research import Assistant, Hit, search_query
from budget_robot.sheet import Book, MemorySheetStore

NOW = dt.datetime(2026, 12, 10, 9, 0)


class FakeLLM:
    """Answers from a table keyed by merchant name; records every prompt it sees."""

    def __init__(self, quick: dict[str, tuple[str, str, float]], researched: dict[str, tuple[str, str, float, str]]):
        self.quick = quick
        self.researched = researched
        self.prompts: list[str] = []
        self.fail = False

    def json(self, system, user, schema):
        self.prompts.append(user)
        if self.fail:
            raise LLMError("LLM server unreachable")
        if "Web search results" in user:
            payee = user.split("Statement text: ", 1)[1].split(" (", 1)[0]
            c, s, conf, reason = self.researched.get(payee, ("Nonsense", "", 0.1, "unclear"))
            return {"category": c, "subcategory": s, "confidence": conf, "reason": reason}
        merchants = user.split("Merchants:\n", 1)[1].split("\n\n", 1)[0].splitlines()
        answers = []
        for line in merchants:
            n, rest = line.split(". ", 1)
            payee = rest.rsplit(" (", 1)[0]
            c, s, conf = self.quick.get(payee, ("Uncategorized", "", 0.2))
            answers.append({"n": n, "category": c, "subcategory": s, "confidence": conf})
        return {"answers": answers}


class FakeSearch:
    def __init__(self):
        self.queries: list[str] = []

    def search(self, query):
        self.queries.append(query)
        return [Hit("Example Pet Barn - pet supplies", "https://pets.example.com", "Pet food and supplies store")]


def make_book(payees):
    store = MemorySheetStore()
    book = Book(store)
    book.ensure_template()
    store.append(
        schema.TRANSACTIONS,
        [
            {
                "id": f"t{i}",
                "date": "2026-11-0" + str(i % 9 + 1),
                "payee": p,
                "payee_raw": p.upper() + " #4417 11/03",
                "amount": amount,
                "status": "needs review",
                "notes": "",
            }
            for i, (p, amount) in enumerate(payees)
        ],
    )
    return store, book


def rows(store, tab):
    return [r.values for r in store.read(tab)]


def test_search_query_keeps_only_the_merchant_name():
    assert search_query("Example Pet Barn 4417") == "Example Pet Barn"
    assert search_query("Zelle To Somebody") is None
    assert search_query("Online Transfer To Savings") is None
    assert search_query("Check 1042") is None
    assert search_query("AB 12345") is None


def test_confident_llm_answers_are_applied_and_unsure_ones_researched():
    store, book = make_book([("Kroger", -50), ("Kroger", -20), ("Example Pet Barn", -42), ("Venmo Somebody", -10)])
    llm = FakeLLM(
        quick={"Kroger": ("food", "groceries", 0.95), "Example Pet Barn": ("Shopping", "", 0.4)},
        researched={"Example Pet Barn": ("Entertainment", "Pets", 0.85, "Pet supply store (pets.example.com)")},
    )
    search = FakeSearch()
    a = Assistant(book, llm, search, min_confidence=0.75, now=lambda: NOW)

    result = a.run()

    txns = {(t["id"]): t for t in rows(store, schema.TRANSACTIONS)}
    assert txns["t0"]["category"] == "Food" and txns["t0"]["subcategory"] == "Groceries"
    assert txns["t0"]["status"] == "auto" and txns["t0"]["confidence"] == "llm 0.95"
    assert txns["t1"]["category"] == "Food"
    assert txns["t2"]["status"] == "needs review" and txns["t2"]["category"] == ""
    assert result.applied_by_llm == 2 and result.researched == 1 and result.queued == 2

    # Only merchant names reach the LLM and the search: no amounts, dates or raw statement text.
    sent = "\n".join(llm.prompts + search.queries)
    assert "42" not in sent and "2026" not in sent and "4417" not in sent
    assert search.queries == ["Example Pet Barn"]  # the person-to-person payment was never searched

    research = {r["payee"]: r for r in rows(store, schema.RESEARCH)}
    pet = research["Example Pet Barn"]
    assert (pet["suggested_category"], pet["suggested_subcategory"]) == ("Entertainment", "Pets")
    assert pet["reason"] == "Pet supply store (pets.example.com)"
    assert pet["sources"] == "https://pets.example.com"
    assert pet["status"] == "waiting for you"
    assert "Not searched" in research["Venmo Somebody"]["reason"]

    # Cached: nothing is asked or searched again.
    llm.prompts.clear()
    assert a.run().queued == 0
    assert llm.prompts == [] and len(search.queries) == 1


def test_accepting_a_suggestion_saves_a_rule_and_fills_in_the_rows():
    store, book = make_book([("Example Pet Barn", -42), ("Example Pet Barn", -18)])
    llm = FakeLLM(quick={}, researched={"Example Pet Barn": ("Entertainment", "Pets", 0.85, "Pet store")})
    a = Assistant(book, llm, FakeSearch(), now=lambda: NOW)
    a.run()
    (r,) = store.read(schema.RESEARCH)
    store.update(schema.RESEARCH, [(r.row, {"decision": "accept"})])

    result = a.run()

    assert result.accepted == 1 and result.filled == 2
    assert rows(store, schema.RESEARCH)[0]["status"] == "applied"
    (rule,) = book.rules()
    assert (rule.pattern, rule.match_type, rule.category, rule.created_by) == (
        "Example Pet Barn",
        "exact",
        "Entertainment",
        "research",
    )
    for t in rows(store, schema.TRANSACTIONS):
        assert (t["category"], t["status"], t["confidence"]) == ("Entertainment", "auto", "research")
    assert a.run().accepted == 0  # applied once


def test_many_accepts_read_and_write_the_rules_tab_once():
    names = [f"Example Shop {i}" for i in range(30)]
    store, book = make_book([(n, -10) for n in names])
    llm = FakeLLM(quick={}, researched={n: ("Shopping", "General & online", 0.6, "A shop") for n in names})
    a = Assistant(book, llm, None, now=lambda: NOW)
    a.run()
    store.update(schema.RESEARCH, [(r.row, {"decision": "accept"}) for r in store.read(schema.RESEARCH)])

    calls = {"read": 0, "append": 0}
    real_read, real_append = store.read, store.append

    def read(tab):
        calls["read"] += tab == schema.RULES
        return real_read(tab)

    def append(tab, new_rows):
        calls["append"] += tab == schema.RULES
        return real_append(tab, new_rows)

    store.read, store.append = read, append  # type: ignore[method-assign]
    result = a.run()

    assert result.accepted == 30 and len(book.rules()) == 30
    assert calls == {"read": 2, "append": 1}  # one read to skip known ids (+ the book.rules() above), one write
    assert a.run().accepted == 0


def test_rejecting_and_bad_categories():
    store, book = make_book([("Mystery Co", -5), ("Other Co", -6)])
    a = Assistant(book, FakeLLM({}, {}), None, now=lambda: NOW)
    a.run()
    mystery, other = store.read(schema.RESEARCH)
    assert mystery.get("reason") == "Your LLM wasn't sure."
    store.update(
        schema.RESEARCH,
        [(mystery.row, {"decision": "reject"}), (other.row, {"decision": "accept", "suggested_category": "Nope"})],
    )
    a.run()
    mystery, other = rows(store, schema.RESEARCH)
    assert mystery["status"] == "rejected"
    assert other["status"] == "pick a category from the Categories tab"
    assert book.rules() == []


def test_llm_outage_leaves_rows_for_the_next_poll():
    store, book = make_book([("Kroger", -50)])
    llm = FakeLLM({"Kroger": ("Food", "Groceries", 0.9)}, {})
    llm.fail = True
    a = Assistant(book, llm, None)
    result = a.run()
    assert result.errors and rows(store, schema.RESEARCH) == []
    llm.fail = False
    assert a.run().applied_by_llm == 1


def test_transfers_and_categorized_rows_are_skipped():
    store, book = make_book([("Kroger", -50)])
    store.update(schema.TRANSACTIONS, [(2, {"transfer_id": "x1"})])
    llm = FakeLLM({}, {})
    Assistant(book, llm, None).run()
    assert llm.prompts == []


@pytest.mark.parametrize(
    "text",
    ['<think>{"no": 1}</think>Sure: {"a": {"b": 2}}', '```json\n{"a": {"b": 2}}\n```'],
)
def test_parse_json(text):
    assert parse_json(text) == {"a": {"b": 2}}


def test_llm_client_falls_back_without_structured_output(monkeypatch):
    import urllib.error

    from budget_robot import llm as llm_mod

    calls = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        body = json.loads(req.data)
        calls.append(body)
        if "response_format" in body:
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
        return Resp(json.dumps({"choices": [{"message": {"content": 'ok {"x": 1}'}}]}).encode())

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", fake_urlopen)
    client = llm_mod.LLM("http://llm.invalid/v1")
    assert client.json("s", "u", {"type": "object"}) == {"x": 1}
    assert len(calls) == 2 and "response_format" not in calls[1]


def test_pipeline_runs_the_assistant_every_poll():
    from budget_robot.drive import MemoryDrive
    from budget_robot.pipeline import Pipeline

    _store, book = make_book([("Kroger", -50)])
    drive = MemoryDrive()
    folders = drive.ensure_folders("Budget Robot")
    assistant = Assistant(book, FakeLLM({"Kroger": ("Food", "Groceries", 0.9)}, {}), None)
    result = Pipeline(drive, book, folders, assistant=assistant).run_once()  # New/ is empty
    assert result.assist is not None and result.assist.applied_by_llm == 1
    assert "LLM categorized 1" in result.summary and result.changed


def test_llm_client_gives_a_cut_off_reply_more_room(monkeypatch):
    from budget_robot import llm as llm_mod

    budgets = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        body = json.loads(req.data)
        budgets.append(body["max_tokens"])
        if body["max_tokens"] < 2000:  # a thinking model spends it all reasoning
            return Resp(json.dumps({"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}).encode())
        return Resp(json.dumps({"choices": [{"message": {"content": '{"x": 1}'}, "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", fake_urlopen)
    assert llm_mod.LLM("http://llm.invalid/v1", max_tokens=1200).json("s", "u", {}) == {"x": 1}
    assert budgets == [1200, 2400]


def test_one_bad_batch_doesnt_hold_up_the_rest():
    payees = [(f"Shop {chr(65 + i)}{chr(65 + i)}", -5) for i in range(12)] + [("Kroger", -50)]
    _store, book = make_book(payees)
    llm = FakeLLM({"Kroger": ("Food", "Groceries", 0.9)}, {})
    real = llm.json
    calls = {"n": 0}

    def flaky(system, user, schema):
        calls["n"] += 1
        if calls["n"] == 1:
            raise LLMError("LLM didn't return JSON")
        return real(system, user, schema)

    llm.json = flaky
    result = Assistant(book, llm, None).run()
    # The failed batch was retried one merchant at a time, so nothing was lost.
    assert result.errors == [] and result.applied_by_llm == 1
    assert calls["n"] == 1 + 10 + 1  # failed batch, 10 single retries, second batch


def test_long_numbers_are_masked_and_old_rows_cleaned_up():
    from budget_robot.models import mask_numbers

    acct = "".join(str(d % 10) for d in range(3, 13))  # a 10-digit run, built so no number literal is committed
    assert mask_numbers(f"{acct} Internet Transfer") == f"••{acct[-4:]} Internet Transfer"
    assert mask_numbers("Store 1234 on 12/03") == "Store 1234 on 12/03"

    store, book = make_book([("Transfer", -5)])
    store.update(schema.TRANSACTIONS, [(2, {"payee_raw": f"{acct} Transfer", "memo": f"to {acct}"})])
    assert book.redact_numbers() == 1
    row = rows(store, schema.TRANSACTIONS)[0]
    assert acct not in row["payee_raw"] + row["memo"]
    assert book.redact_numbers() == 0


def test_budget_formulas_use_dates_and_are_refreshed():
    store, book = make_book([])
    store.update(schema.BUDGET, [(2, {"this_month": "=0"})])
    assert book.refresh_budget_formulas() > 0
    this_month = rows(store, schema.BUDGET)[0]["this_month"]
    assert "Transactions!$B:$B" in this_month and "Transactions!$C:$C" not in this_month
    uncategorized = next(r for r in rows(store, schema.BUDGET) if r["category"] == "Uncategorized")
    assert '$G:$G,"",' in uncategorized["this_month"] and '$G:$G,"",' in uncategorized["avg_12_months"]
    assert '"",' not in this_month


def test_retry_research_clears_only_unanswered_rows():
    store, book = make_book([("Mystery Co", -5), ("Example Pet Barn", -42)])
    llm = FakeLLM({}, {"Example Pet Barn": ("Entertainment", "Pets", 0.85, "Pet store")})
    Assistant(book, llm, FakeSearch()).run()
    assert len(store.read(schema.RESEARCH)) == 2  # Mystery Co searched too, found nothing useful
    store.append(schema.RESEARCH, [{"payee": "Unsure Co", "status": "waiting for you", "key": "UNSURE CO"}])
    assert book.clear_unanswered_research() == 1
    assert [r["key"] for r in rows(store, schema.RESEARCH)] == ["MYSTERY CO", "EXAMPLE PET BARN"]


def test_llm_results_are_written_in_one_update():
    store, book = make_book([(f"Shop {chr(65 + i)}{chr(65 + i)}", -5) for i in range(25)])
    quick = {f"Shop {chr(65 + i)}{chr(65 + i)}": ("Shopping", "", 0.9) for i in range(25)}
    writes = []
    real = store.update

    def counting(tab, updates):
        writes.append(tab)
        real(tab, updates)

    store.update = counting
    assert Assistant(book, FakeLLM(quick, {}), None).run().applied_by_llm == 25
    assert writes.count(schema.TRANSACTIONS) == 1
