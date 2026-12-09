"""OFX, QFX and QBO statements.

All three are the same format: QFX is Quicken's name for OFX and QBO is QuickBooks'. Banks write both the old SGML
dialect (OFX 1.x, where leaf tags are not closed) and the XML one (OFX 2.x), often with small mistakes, so this is
a tolerant reader rather than a validating one. Only bank and credit card statements are read here; investment
statements are noted and skipped until Phase 4.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from budget_robot.models import Account, Statement, Transaction, mask_account
from budget_robot.parsers import ParseError

_TOKEN = re.compile(r"<(/?)([A-Za-z0-9_.]+)>([^<]*)")

ACCOUNT_TYPES = {
    "CHECKING": "Checking",
    "SAVINGS": "Savings",
    "MONEYMRKT": "Money market",
    "CREDITLINE": "Credit line",
    "CD": "CD",
}


@dataclass
class Node:
    name: str
    value: str = ""
    children: list[Node] = field(default_factory=list)

    def find(self, path: str) -> Node | None:
        """First descendant matching a slash-separated path of tag names (each step searched at any depth)."""
        node: Node | None = self
        for step in path.split("/"):
            if node is None:
                return None
            node = node._find_one(step)
        return node

    def _find_one(self, name: str) -> Node | None:
        for child in self.children:
            if child.name == name:
                return child
            hit = child._find_one(name)
            if hit is not None:
                return hit
        return None

    def find_all(self, name: str) -> list[Node]:
        out: list[Node] = []
        for child in self.children:
            if child.name == name:
                out.append(child)
            else:
                out.extend(child.find_all(name))
        return out

    def text(self, path: str) -> str:
        node = self.find(path)
        return node.value.strip() if node is not None else ""


def decode(data: bytes) -> str:
    head = data[:600].decode("ascii", errors="ignore").upper()
    if "CHARSET:1252" in head or 'ENCODING="WINDOWS-1252"' in head:
        return data.decode("cp1252", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def parse_tree(text: str) -> Node:
    start = text.upper().find("<OFX>")
    if start < 0:
        raise ParseError("No <OFX> element: this doesn't look like an OFX, QFX or QBO file.")
    root = Node("ROOT")
    stack = [root]
    tokens = list(_TOKEN.finditer(text, start))
    i = 0
    while i < len(tokens):
        closing, raw_name, raw_value = tokens[i].groups()
        name = raw_name.upper()
        value = raw_value.strip()
        if closing:
            # Close the matching element, and any unclosed elements opened inside it.
            for depth in range(len(stack) - 1, 0, -1):
                if stack[depth].name == name:
                    del stack[depth:]
                    break
        elif value:
            stack[-1].children.append(Node(name, value))
            nxt = tokens[i + 1] if i + 1 < len(tokens) else None
            if nxt is not None and nxt.group(1) and nxt.group(2).upper() == name:
                i += 1  # XML style: skip the leaf's own closing tag
        else:
            node = Node(name)
            stack[-1].children.append(node)
            stack.append(node)
        i += 1
    ofx = root.find("OFX")
    if ofx is None:
        raise ParseError("The file has no readable OFX content.")
    return ofx


def parse_date(value: str) -> dt.date:
    digits = re.match(r"\s*(\d{8})", value)
    if not digits:
        raise ParseError(f"Unreadable OFX date {value!r}.")
    return dt.datetime.strptime(digits.group(1), "%Y%m%d").date()


def parse_amount(value: str) -> Decimal:
    v = value.strip().replace(" ", "")
    if "," in v and "." not in v:
        v = v.replace(",", ".")  # some banks use a decimal comma
    v = v.replace(",", "")
    try:
        return Decimal(v)
    except InvalidOperation as e:
        raise ParseError(f"Unreadable OFX amount {value!r}.") from e


def _institution(ofx: Node) -> str:
    return ofx.text("SONRS/FI/ORG") or ofx.text("INTU.BID") or ""


def _statement(rs: Node, institution: str, credit_card: bool) -> Statement:
    if credit_card:
        acct_node = rs.find("CCACCTFROM")
        acct_type = "Credit card"
    else:
        acct_node = rs.find("BANKACCTFROM")
        raw_type = acct_node.text("ACCTTYPE").upper() if acct_node else ""
        acct_type = ACCOUNT_TYPES.get(raw_type, raw_type.title())
    acct_id = acct_node.text("ACCTID") if acct_node else ""
    account = Account(institution=institution, last4=mask_account(acct_id), type=acct_type)
    st = Statement(account=account)

    tranlist = rs.find("BANKTRANLIST")
    if tranlist is not None:
        if tranlist.text("DTSTART"):
            st.start = parse_date(tranlist.text("DTSTART"))
        if tranlist.text("DTEND"):
            st.end = parse_date(tranlist.text("DTEND"))
        for trn in tranlist.find_all("STMTTRN"):
            posted = trn.text("DTPOSTED") or trn.text("DTUSER")
            if not posted or not trn.text("TRNAMT"):
                continue
            name = trn.text("NAME") or trn.text("PAYEE/NAME")
            memo = trn.text("MEMO")
            st.transactions.append(
                Transaction(
                    date=parse_date(posted),
                    amount=parse_amount(trn.text("TRNAMT")),
                    payee_raw=name or memo,
                    memo=memo if name else "",
                    account=account.label,
                    account_key=account.key,
                    fitid=trn.text("FITID"),
                    txn_type=trn.text("TRNTYPE").upper(),
                )
            )
    ledger = rs.find("LEDGERBAL")
    if ledger is not None and ledger.text("BALAMT"):
        st.balance = parse_amount(ledger.text("BALAMT"))
        if ledger.text("DTASOF"):
            st.balance_date = parse_date(ledger.text("DTASOF"))
    return st


def parse(data: bytes) -> list[Statement]:
    ofx = parse_tree(decode(data))
    institution = _institution(ofx)
    statements = [_statement(rs, institution, credit_card=False) for rs in ofx.find_all("STMTRS")]
    statements += [_statement(rs, institution, credit_card=True) for rs in ofx.find_all("CCSTMTRS")]
    if ofx.find_all("INVSTMTRS"):
        note = Statement(account=Account(institution=institution, type="Investment"))
        note.notes.append("Investment statement skipped: investment imports arrive in a later phase.")
        statements.append(note)
    if not statements:
        raise ParseError("The OFX file has no bank, credit card or investment statement in it.")
    return statements
