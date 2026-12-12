"""Helping with transactions no rule covers: first your LLM, then (if it isn't sure) a web search.

Every poll, for each merchant whose transactions still say "needs review":

1. Your LLM gets the merchant name, whether money went in or out, and your category list. Nothing else.
   If it is confident (``llm_confidence`` or more), its category is applied, marked "llm 0.9" in confidence.
2. Otherwise, if web research is on, the merchant name alone (digits removed) is searched on your own SearxNG,
   and the LLM reads the results and suggests a category with a short reason and its sources.
3. Every suggestion that wasn't applied waits in the Research tab, one row per merchant. That row is also the
   cache: a merchant is only asked about or searched once. Type "accept" in its decision column (after editing
   the suggested category, if you like) and the worker saves a rule and fills in the waiting transactions.
   Type "reject" and it never asks about that merchant again.

Person-to-person payments, checks, transfers and the like are never searched: the name in them may be a person's.
Amounts, dates and account numbers never leave the worker, and nothing at all goes to the search unless you set
``searxng_url``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from budget_robot import schema
from budget_robot.categorize import STATUS_AUTO, STATUS_REVIEW, to_decimal
from budget_robot.llm import LLMError
from budget_robot.sheet import Book, Record, Row

log = logging.getLogger(__name__)

ACCEPT = "accept"
REJECT = "reject"
PENDING = "waiting for you"
APPLIED = "applied"
REJECTED = "rejected"

LLM_BATCH = 10

# Payee words that mean the "merchant" is probably a person, or money moving between your own accounts.
_NEVER_SEARCH = re.compile(
    r"\b(ZELLE|VENMO|CASH ?APP|SQUARE CASH|PAYPAL \*?INST XFER|APPLE CASH|CHECK|CHEQUE|CHK|TRANSFER|XFER|PAYROLL|"
    r"DIRECT DEP|DEPOSIT|ATM|WITHDRAWAL|INTEREST|DIVIDEND|REFUND|PAYMENT THANK|P2P|WIRE|MOBILE DEP|REMOTE DEP|"
    r"CASHBACK|CASH BACK|FEE)\b",
    re.IGNORECASE,
)


class ChatJSON(Protocol):
    def json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class Hit:
    title: str
    url: str
    snippet: str


class Search(Protocol):
    def search(self, query: str) -> list[Hit]: ...


class SearchError(Exception):
    pass


class SearxNG:
    """A self-hosted SearxNG instance with the json output format turned on."""

    def __init__(self, base_url: str, timeout: float = 20.0, max_hits: int = 6) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_hits = max_hits

    def search(self, query: str) -> list[Hit]:
        params = urllib.parse.urlencode({"q": query, "format": "json", "safesearch": 1})
        req = urllib.request.Request(f"{self.base_url}/search?{params}", headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise SearchError(f"search answered {e.code} (is the json format enabled?)") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise SearchError(f"search unreachable: {e}") from e
        hits = []
        for r in data.get("results", [])[: self.max_hits]:
            hits.append(
                Hit(str(r.get("title", ""))[:200], str(r.get("url", ""))[:300], str(r.get("content", ""))[:400])
            )
        return hits


def merchant_key(payee: str) -> str:
    return " ".join(payee.upper().split())


def search_query(payee: str) -> str | None:
    """What may be sent to the web search for this payee, or None if it must not be searched.

    Digits are dropped (store, card and reference numbers), and payees that look like people or money movement
    are never searched.
    """
    if _NEVER_SEARCH.search(payee):
        return None
    text = re.sub(r"[^A-Za-z&' .-]", " ", payee)
    text = " ".join(w for w in text.split() if len(w.strip(".-'")) > 1 or w == "&")
    if sum(c.isalpha() for c in text) < 3:
        return None
    return text[:80]


@dataclass
class Categories:
    """The Categories tab: what the LLM may choose from."""

    pairs: list[tuple[str, str]]
    kinds: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: list[tuple[str, str, str]]) -> Categories:
        return cls([(c, s) for c, s, _k in rows], {c: k for c, _s, k in rows})

    def prompt_list(self) -> str:
        lines: dict[str, list[str]] = {}
        for c, s in self.pairs:
            lines.setdefault(c, [])
            if s:
                lines[c].append(s)
        return "\n".join(f"- {c}: {', '.join(subs)}" if subs else f"- {c}" for c, subs in lines.items())

    def canonical(self, category: str, subcategory: str) -> tuple[str, str] | None:
        """The matching (category, subcategory) from the tab, ignoring case; None if the category isn't there."""
        cat = next((c for c, _s in self.pairs if c.lower() == category.strip().lower()), None)
        if cat is None:
            return None
        sub = next((s for c, s in self.pairs if c == cat and s.lower() == subcategory.strip().lower()), "")
        return cat, sub


_SYSTEM = (
    "You sort bank transactions into a household budget's categories. You get only merchant names as they appear "
    "on a statement. Choose the category and subcategory from the list you are given, copied exactly. Give your "
    "confidence from 0 to 1: 0.9 or more only when the merchant is well known and the category is obvious. If you "
    "don't recognize the merchant, say so with a low confidence rather than guessing. Card purchases can read "
    "like withdrawals: use Cash & ATM only for cash taken out at an ATM or teller. Payments to a credit card "
    "company are Transfer."
)

_BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "category": {"type": "string"},
                    "subcategory": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "required": ["n", "category", "subcategory", "confidence"],
            },
        }
    },
    "required": ["answers"],
}

_RESEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string"},
        "subcategory": {"type": "string"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["category", "subcategory", "confidence", "reason"],
}


@dataclass
class Guess:
    category: str = ""
    subcategory: str = ""
    confidence: float = 0.0
    reason: str = ""
    sources: list[str] = field(default_factory=list)


@dataclass
class Merchant:
    key: str
    payee: str
    direction: str  # "money out", "money in" or "both"
    rows: list[Record]


@dataclass
class AssistResult:
    applied_by_llm: int = 0  # transactions
    researched: int = 0  # merchants searched
    queued: int = 0  # merchants added to the Research tab
    accepted: int = 0  # merchants you accepted this poll
    filled: int = 0  # transactions filled in from accepted suggestions
    errors: list[str] = field(default_factory=list)


def _confidence(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _rule_id(key: str) -> str:
    return "res-" + hashlib.sha1(key.encode()).hexdigest()[:8]


class Assistant:
    def __init__(
        self,
        book: Book,
        llm: ChatJSON | None,
        search: Search | None = None,
        *,
        min_confidence: float = 0.75,
        llm_per_poll: int = 200,
        research_per_poll: int = 20,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now().replace(microsecond=0),
        progress: Callable[[], None] = lambda: None,
    ) -> None:
        self.progress = progress  # called after each LLM request, so a long poll still shows it's alive
        self.book = book
        self.llm = llm
        self.search = search
        self.min_confidence = min_confidence
        self.llm_per_poll = llm_per_poll
        self.research_per_poll = research_per_poll
        self.now = now

    def run(self) -> AssistResult:
        """One pass. Transaction updates are collected and written together, to stay within Sheets' write quota."""
        self._pending: list[tuple[int, Row]] = []
        try:
            return self._run()
        finally:
            self._flush()

    def _flush(self) -> None:
        if self._pending:
            self.book.store.update(schema.TRANSACTIONS, self._pending)
            self._pending = []

    def _run(self) -> AssistResult:
        result = AssistResult()
        research = {r.get("key"): r for r in self.book.store.read(schema.RESEARCH) if r.get("key")}
        merchants = self._waiting_merchants()
        self._apply_decisions(research, merchants, result)
        if self.llm is None:
            return result
        todo = [m for m in merchants.values() if m.key not in research][: self.llm_per_poll]
        if not todo:
            return result
        categories = Categories.from_rows(self.book.categories())
        guesses = self._ask_llm(todo, categories, result)
        new_rows: list[Row] = []
        searches = 0
        for m in todo:
            guess = guesses.get(m.key)
            if guess is None:  # the LLM failed for this batch; try again next poll
                continue
            if guess.category and guess.confidence >= self.min_confidence:
                self._fill(m, guess.category, guess.subcategory, f"llm {guess.confidence:.2f}", "")
                result.applied_by_llm += len(m.rows)
                continue
            query = search_query(m.payee) if self.search is not None else None
            if query is not None and searches < self.research_per_poll:
                searches += 1
                researched = self._research(m, query, categories, result)
                if researched is None:
                    continue  # search or LLM failed; try again next poll
                guess = researched
                result.researched += 1
            elif query is not None:
                continue  # over this poll's search budget; next poll
            new_rows.append(self._research_row(m, guess, searched=query is not None))
        self._flush()
        if new_rows:
            self.book.store.append(schema.RESEARCH, new_rows)
            result.queued += len(new_rows)
        return result

    # -- what's waiting

    def _waiting_merchants(self) -> dict[str, Merchant]:
        merchants: dict[str, Merchant] = {}
        for r in self.book.transactions():
            if r.get("status") != STATUS_REVIEW or r.get("category").strip() or r.get("transfer_id").strip():
                continue
            payee = r.get("payee").strip() or r.get("payee_raw").strip()
            if not payee:
                continue
            key = merchant_key(payee)
            amount = to_decimal(r.get("amount"))
            direction = "money in" if amount is not None and amount > 0 else "money out"
            m = merchants.get(key)
            if m is None:
                merchants[key] = Merchant(key, payee, direction, [r])
            else:
                m.rows.append(r)
                if m.direction != direction:
                    m.direction = "both"
        return merchants

    # -- your decisions in the Research tab

    def _apply_decisions(
        self, research: dict[str, Record], merchants: dict[str, Merchant], result: AssistResult
    ) -> None:
        categories: Categories | None = None
        updates: list[tuple[int, Row]] = []
        rules: list[Row] = []
        for key, r in research.items():
            decision = r.get("decision").strip().lower()
            status = r.get("status").strip()
            if decision == REJECT and status != REJECTED:
                updates.append((r.row, {"status": REJECTED}))
            if decision != ACCEPT or status == APPLIED:
                continue
            if categories is None:
                categories = Categories.from_rows(self.book.categories())
            picked = categories.canonical(r.get("suggested_category"), r.get("suggested_subcategory"))
            if picked is None:
                updates.append((r.row, {"status": "pick a category from the Categories tab"}))
                continue
            rules.append(
                {
                    "id": _rule_id(key),
                    "pattern": r.get("payee").strip(),
                    "match_type": "exact",
                    "category": picked[0],
                    "subcategory": picked[1],
                    "created_by": "research",
                    "notes": r.get("reason")[:200],
                }
            )
            m = merchants.pop(key, None)
            if m is not None:
                self._fill(m, picked[0], picked[1], "research", _rule_id(key))
                result.filled += len(m.rows)
            updates.append((r.row, {"status": APPLIED}))
            result.accepted += 1
        self.book.add_rules(rules)  # all at once: one read and one write, not one of each per accept
        self.book.store.update(schema.RESEARCH, updates)

    def _fill(self, m: Merchant, category: str, subcategory: str, confidence: str, rule_id: str) -> None:
        row: Row = {
            "category": category,
            "subcategory": subcategory,
            "status": STATUS_AUTO,
            "confidence": confidence,
            "ai_category": category,
        }
        if rule_id:
            row["rule_id"] = rule_id
        self._pending.extend((r.row, dict(row)) for r in m.rows)

    # -- the LLM

    def _ask_llm(self, todo: list[Merchant], categories: Categories, result: AssistResult) -> dict[str, Guess]:
        assert self.llm is not None
        out: dict[str, Guess] = {}
        failures = 0
        for start in range(0, len(todo), LLM_BATCH):
            batch = todo[start : start + LLM_BATCH]
            self.progress()
            try:
                out.update(self._ask_batch(batch, categories))
                failures = 0
                continue
            except LLMError as e:
                log.warning("LLM categorizing failed for merchants %d-%d: %s", start + 1, start + len(batch), e)
                if "unreachable" in str(e):
                    result.errors.append(str(e))
                    break  # the server is down; try again next poll
            # Ask about each merchant on its own: a smaller question usually gets an answer.
            got = 0
            for m in batch:
                try:
                    out.update(self._ask_batch([m], categories))
                    got += 1
                except LLMError as e:
                    log.warning("LLM categorizing failed for one merchant: %s", e)
            if got == 0:
                result.errors.append("LLM didn't return JSON")
                failures += 1
                if failures >= 2:
                    break  # the server is struggling; try again next poll
        return out

    def _ask_batch(self, batch: list[Merchant], categories: Categories) -> dict[str, Guess]:
        assert self.llm is not None
        listing = "\n".join(f"{i}. {m.payee} ({m.direction})" for i, m in enumerate(batch, start=1))
        user = (
            f"Categories (category: subcategories):\n{categories.prompt_list()}\n\n"
            f"Merchants:\n{listing}\n\n"
            'Answer {"answers": [{"n": 1, "category": "...", "subcategory": "...", "confidence": 0.0}, ...]} '
            "with one answer per merchant. Use an empty subcategory if none fits."
        )
        reply = self.llm.json(_SYSTEM, user, _BATCH_SCHEMA)
        raw = reply.get("answers")
        answers: list[Any] = raw if isinstance(raw, list) else []
        by_n: dict[int, dict[str, Any]] = {}
        for a in answers:
            if isinstance(a, dict) and str(a.get("n", "")).strip().isdigit():
                by_n[int(str(a["n"]).strip())] = a
        out: dict[str, Guess] = {}
        for i, m in enumerate(batch, start=1):
            a = by_n.get(i, {})
            picked = categories.canonical(str(a.get("category", "")), str(a.get("subcategory", "")))
            if picked is None:
                out[m.key] = Guess()  # unknown category or no answer: treat as "not sure"
            else:
                out[m.key] = Guess(picked[0], picked[1], _confidence(a.get("confidence")))
        return out

    def _research(self, m: Merchant, query: str, categories: Categories, result: AssistResult) -> Guess | None:
        assert self.llm is not None and self.search is not None
        try:
            hits = self.search.search(query)
        except SearchError as e:
            result.errors.append(str(e))
            log.warning("Research search failed: %s", e)
            return None
        if not hits:
            return Guess(reason="The search found nothing.")
        found = "\n".join(f"[{i}] {h.title} ({h.url}): {h.snippet}" for i, h in enumerate(hits, start=1))
        user = (
            f"Categories (category: subcategories):\n{categories.prompt_list()}\n\n"
            f"Statement text: {m.payee} ({m.direction})\n\nWeb search results for {query!r}:\n{found}\n\n"
            "What kind of business is this, and which category fits? Answer "
            '{"category": "...", "subcategory": "...", "confidence": 0.0, "reason": "..."} where reason is one '
            'short sentence a person can check, such as "Online pet supply store (chewy.com)". If the results '
            "don't identify the business, give a low confidence."
        )
        try:
            a = self.llm.json(_SYSTEM, user, _RESEARCH_SCHEMA)
        except LLMError as e:
            result.errors.append(str(e))
            log.warning("LLM research failed: %s", e)
            return None
        picked = categories.canonical(str(a.get("category", "")), str(a.get("subcategory", "")))
        reason = " ".join(str(a.get("reason", "")).split())[:200]
        sources = [h.url for h in hits[:3] if h.url]
        if picked is None:
            return Guess(reason=reason or "No category fit.", sources=sources)
        return Guess(picked[0], picked[1], _confidence(a.get("confidence")), reason, sources)

    def _research_row(self, m: Merchant, g: Guess, searched: bool) -> Row:
        reason = g.reason or ("Your LLM wasn't sure." if not searched else "")
        if not searched and self.search is not None and search_query(m.payee) is None:
            reason = (reason + " Not searched: looks like a person or a transfer.").strip()
        return {
            "payee": m.payee,
            "suggested_category": g.category,
            "suggested_subcategory": g.subcategory,
            "confidence": round(g.confidence, 2) if g.category else "",
            "reason": reason,
            "sources": "\n".join(g.sources),
            "transactions": len(m.rows),
            "decision": "",
            "status": PENDING,
            "searched_at": self.now() if searched else "",
            "key": m.key,
        }
