"""OFX, QFX and QBO statements.

All three are the same format: QFX is Quicken's name for OFX and QBO is QuickBooks'. Banks write both the old SGML
dialect (OFX 1.x, where leaf tags are not closed) and the XML one (OFX 2.x), often with small mistakes, so this is
a tolerant reader rather than a validating one. It reads bank, credit card and investment statements; for an
investment account that means its positions, cash and activity (buys, sells, dividends, contributions, fees).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from budget_robot.models import (
    FLOW_CONTRIBUTION,
    FLOW_FEE,
    FLOW_INCOME,
    FLOW_OTHER,
    FLOW_TRADE,
    FLOW_WITHDRAWAL,
    Account,
    Activity,
    Holding,
    Statement,
    Transaction,
    mask_account,
)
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


# ------------------------------------------------------------------------------------------------ investments

SECURITY_TYPES = {
    "STOCK": "Stock",
    "MF": "Fund",
    "DEBT": "Bond",
    "OPT": "Option",
    "OTHER": "Other",
}
INCOME_TYPES = {
    "DIV": "dividend",
    "INTEREST": "interest",
    "CGLONG": "capital gain",
    "CGSHORT": "capital gain",
    "MISC": "income",
}


@dataclass
class Security:
    symbol: str
    name: str
    type: str


def _securities(ofx: Node) -> dict[str, Security]:
    """The security list, by unique id (usually a CUSIP): ticker, name and type."""
    out: dict[str, Security] = {}
    seclist = ofx.find("SECLIST")
    if seclist is None:
        return out
    for info in seclist.children:
        if not info.name.endswith("INFO"):
            continue
        uid = info.text("SECINFO/SECID/UNIQUEID")
        if not uid:
            continue
        out[uid] = Security(
            symbol=info.text("SECINFO/TICKER") or uid,
            name=info.text("SECINFO/SECNAME"),
            type=SECURITY_TYPES.get(info.name[: -len("INFO")], "Other"),
        )
    return out


def _decimal_or_none(value: str) -> Decimal | None:
    return parse_amount(value) if value.strip() else None


def _security(node: Node, securities: dict[str, Security], fallback_type: str = "") -> Security:
    uid = node.text("SECID/UNIQUEID")
    if uid in securities:
        return securities[uid]
    return Security(symbol=uid, name="", type=fallback_type)


def _holdings(rs: Node, securities: dict[str, Security]) -> list[Holding]:
    out: list[Holding] = []
    poslist = rs.find("INVPOSLIST")
    for pos in poslist.children if poslist is not None else []:
        inv = pos.find("INVPOS")
        if inv is None or not inv.text("MKTVAL"):
            continue
        sec = _security(inv, securities, SECURITY_TYPES.get(pos.name[3:], "Other"))
        out.append(
            Holding(
                symbol=sec.symbol,
                name=sec.name,
                value=parse_amount(inv.text("MKTVAL")),
                quantity=_decimal_or_none(inv.text("UNITS")),
                price=_decimal_or_none(inv.text("UNITPRICE")),
                security_type=sec.type or SECURITY_TYPES.get(pos.name[3:], "Other"),
            )
        )
    cash = rs.text("INVBAL/AVAILCASH")
    if cash and parse_amount(cash) != 0:
        out.append(Holding(symbol="Cash", name="Cash", value=parse_amount(cash), security_type="Cash"))
    return out


def _activity_one(node: Node, securities: dict[str, Security]) -> Activity | None:
    """One entry of INVTRANLIST, or None for an entry with no date."""
    kind = node.name
    if kind == "INVBANKTRAN":
        trn = node.find("STMTTRN")
        if trn is None or not trn.text("TRNAMT"):
            return None
        posted = trn.text("DTPOSTED") or trn.text("DTUSER")
        if not posted:
            return None
        amount = parse_amount(trn.text("TRNAMT"))
        trntype = trn.text("TRNTYPE").upper()
        if trntype in ("INT", "DIV"):
            action, flow = ("interest" if trntype == "INT" else "dividend"), FLOW_INCOME
        elif trntype in ("FEE", "SRVCHG"):
            action, flow = "fee", FLOW_FEE
        elif amount >= 0:
            action, flow = "contribution", FLOW_CONTRIBUTION
        else:
            action, flow = "withdrawal", FLOW_WITHDRAWAL
        name = trn.text("NAME") or trn.text("PAYEE/NAME")
        memo = trn.text("MEMO")
        return Activity(
            date=parse_date(posted),
            action=action,
            flow=flow,
            amount=amount,
            description=" ".join(p for p in (name, memo) if p),
            fitid=trn.text("FITID"),
        )

    tran = node.find("INVTRAN")
    if tran is None:
        return None
    when = tran.text("DTTRADE") or tran.text("DTSETTLE")
    if not when:
        return None
    sec = _security(node, securities)
    total = _decimal_or_none(node.text("TOTAL"))
    units = _decimal_or_none(node.text("UNITS"))
    price = _decimal_or_none(node.text("UNITPRICE"))
    if total is None and units is not None and price is not None:
        total = units * price
    size = abs(total) if total is not None else Decimal(0)
    memo = tran.text("MEMO")
    source = node.text("INV401KSOURCE")

    if kind.startswith("BUY"):
        if source:
            # A 401(k) buy that comes with its money: a contribution (yours, or your employer's match).
            action, flow, amount = "contribution", FLOW_CONTRIBUTION, size
            memo = memo or f"Contribution ({source.lower()})"
        else:
            action, flow, amount = "buy", FLOW_TRADE, -size
    elif kind.startswith("SELL"):
        action, flow, amount = "sell", FLOW_TRADE, size
    elif kind == "INCOME":
        action, flow, amount = INCOME_TYPES.get(node.text("INCOMETYPE").upper(), "income"), FLOW_INCOME, size
    elif kind == "REINVEST":
        # Income spent at once on more shares: it counts as income, and the cash never shows.
        income = INCOME_TYPES.get(node.text("INCOMETYPE").upper(), "income")
        action, flow, amount = "reinvest", FLOW_INCOME, size
        memo = memo or f"Reinvested {income}"
    elif kind in ("INVEXPENSE", "MARGININTEREST"):
        action, flow, amount = "fee", FLOW_FEE, -size
    elif kind == "TRANSFER":
        direction = node.text("TFERACTION").upper()
        action, flow, amount = ("transfer in" if direction == "IN" else "transfer out"), FLOW_OTHER, Decimal(0)
    elif kind == "RETOFCAP":
        action, flow, amount = "return of capital", FLOW_OTHER, size
    elif kind == "SPLIT":
        action, flow, amount = "split", FLOW_OTHER, Decimal(0)
    else:
        action, flow, amount = kind.lower(), FLOW_OTHER, total or Decimal(0)
    return Activity(
        date=parse_date(when),
        action=action,
        flow=flow,
        amount=amount,
        symbol=sec.symbol,
        security=sec.name,
        quantity=units,
        price=price,
        description=memo,
        fitid=tran.text("FITID"),
    )


def _investment_statement(rs: Node, institution: str, securities: dict[str, Security]) -> Statement:
    acct_node = rs.find("INVACCTFROM")
    acct_id = acct_node.text("ACCTID") if acct_node else ""
    is_401k = rs.find("INV401K") is not None or rs.find("INV401KSOURCE") is not None
    institution = institution or (acct_node.text("BROKERID") if acct_node else "")
    account = Account(institution=institution, last4=mask_account(acct_id), type="401(k)" if is_401k else "Investment")
    st = Statement(account=account)
    tranlist = rs.find("INVTRANLIST")
    if tranlist is not None:
        if tranlist.text("DTSTART"):
            st.start = parse_date(tranlist.text("DTSTART"))
        if tranlist.text("DTEND"):
            st.end = parse_date(tranlist.text("DTEND"))
        for node in tranlist.children:
            a = _activity_one(node, securities)
            if a is not None:
                a.account_key = account.key
                st.activity.append(a)
    st.holdings = _holdings(rs, securities)
    as_of = rs.text("DTASOF") or (tranlist.text("DTEND") if tranlist is not None else "")
    if as_of:
        st.holdings_date = parse_date(as_of)
    if st.holdings and st.holdings_date is not None:
        st.balance = sum((h.value for h in st.holdings), Decimal(0))
        st.balance_date = st.holdings_date
    elif not st.holdings:
        st.holdings_date = None
    return st


def parse(data: bytes) -> list[Statement]:
    ofx = parse_tree(decode(data))
    institution = _institution(ofx)
    statements = [_statement(rs, institution, credit_card=False) for rs in ofx.find_all("STMTRS")]
    statements += [_statement(rs, institution, credit_card=True) for rs in ofx.find_all("CCSTMTRS")]
    invs = ofx.find_all("INVSTMTRS")
    if invs:
        securities = _securities(ofx)
        statements += [_investment_statement(rs, institution, securities) for rs in invs]
    if not statements:
        raise ParseError("The OFX file has no bank, credit card or investment statement in it.")
    return statements
