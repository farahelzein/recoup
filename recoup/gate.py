"""The proof gate.

The model proposes; this file decides. It contains no model calls. A claim is accepted only when
every quote exists in the paperwork, every number sits inside its quote, the agent has opened every
document that could prove it wrong, and the arithmetic, which only this file performs, holds.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .documents import Document, Library, money, number, numbers, squash

CENT = Decimal("0.01")
TERMS = ("contract", "amendment")
PRICE_SOURCES = ("contract", "amendment", "purchase_order")

# role -> which kinds of document may prove it, and how the number must be written
ROLES: dict[str, tuple[tuple[str, ...], str]] = {
    "billed_qty": (("invoice",), "number"),
    "billed_price": (("invoice",), "money"),
    "line_total": (("invoice",), "money"),
    "earlier_total": (("invoice",), "money"),
    "agreed_price": (PRICE_SOURCES, "money"),
    "received_qty": (("delivery_note",), "number"),
    "min_qty": (TERMS, "number"),
    "discount_percent": (TERMS, "percent"),
    "cap_percent": (TERMS, "percent"),
    "fee_limit": (TERMS, "money"),
    "terms": (TERMS, "text"),
    "credited_amount": (("credit_note",), "money"),
}
GOODS = {"billed_qty", "billed_price", "line_total"}
REPEATABLE = {"received_qty", "terms", "credited_amount"}
# Roles whose quote must name the item being discussed.
NAMES_ITEM = GOODS | {"agreed_price", "received_qty", "earlier_total", "min_qty", "discount_percent",
                      "cap_percent", "fee_limit", "credited_amount"}

# claim -> (plain-English label, required roles, optional roles)
CLAIMS: dict[str, tuple[str, set[str], set[str]]] = {
    "price_above_agreed": ("Billed above the agreed price", GOODS | {"agreed_price"}, {"credited_amount"}),
    "short_delivery": ("Billed for goods not received", GOODS | {"received_qty"}, {"credited_amount"}),
    "duplicate_billing": ("Same order billed twice", {"line_total", "earlier_total"}, {"credited_amount"}),
    "math_error": ("Line total does not add up", GOODS, {"credited_amount"}),
    "unagreed_fee": ("Fee the contract does not allow", {"line_total", "terms"}, {"credited_amount"}),
    "fee_above_cap": ("Fee above the contract limit", {"line_total"},
                      {"cap_percent", "fee_limit", "credited_amount"}),
    "missed_volume_discount": ("Volume discount not applied",
                               GOODS | {"min_qty", "discount_percent"}, {"credited_amount"}),
}
FEE_CLAIMS = {"unagreed_fee", "fee_above_cap"}
# Only these can become a standing rule. A short delivery is never "fine from now on".
RULEABLE = {"price_above_agreed", "unagreed_fee", "fee_above_cap"}


@dataclass
class Fact:
    role: str
    doc_id: str
    quote: str
    value: str = ""

    @property
    def number(self) -> Decimal:
        return number(self.value)


@dataclass
class Line:
    line_no: int
    item: str
    quote: str
    checks: list[str]
    total: Decimal
    is_fee: bool = False


@dataclass
class Plan:
    invoice_id: str
    lines: dict[int, Line]
    subtotal: Decimal
    gap: Decimal = Decimal(0)


@dataclass
class Verdict:
    line_no: int
    kind: str  # dispute | clear | ask
    claim: str = ""
    amount: Decimal = Decimal(0)
    working: str = ""
    facts: list[Fact] = field(default_factory=list)
    note: str = ""


class Rejected(Exception):
    """Raised with a message the agent can act on."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule


def cents(x: Decimal) -> Decimal:
    return x.quantize(CENT, ROUND_HALF_UP)


_COLUMN = re.compile(r"\b(ordered|accepted|received|delivered|supplied|shipped|dispatched|outstanding|short|rejected|damaged|"
                     r"back ?order(?:ed)?|quantity|qty|weight|price|rate|amount|value|hsn)\b", re.I)


def delivered(doc: Document, row: str) -> Decimal | None:
    """The delivered quantity in a delivery-note row, using the column headings when there are several numbers."""
    vals = [Decimal(n) for n in numbers(row)]
    for header in doc.rows:
        names = [c.casefold() for c in _COLUMN.findall(header)]
        arrived = ("accepted", "received", "delivered", "supplied", "shipped", "dispatched")
        if any(n in arrived for n in names):  # "Delivered qty" is one column
            names = [n for n in names if n not in ("qty", "quantity")]
        hit = next((names.index(n) for n in (*arrived, "quantity", "qty") if n in names), None)
        if len(names) > 1 and hit is not None and not numbers(header):
            return vals[-len(names):][hit] if len(vals) >= len(names) else None
    return vals[-1] if vals else None


_INVOICE_COLUMN = re.compile(r"\b(?:(?:taxable|net|gross|total|line|tax|vat|gst|cgst|sgst|igst|disc(?:ount)?) )?"
                             r"(qty|quantity|hours|units|price|rate|cost|hsn|sac|disc(?:ount)?|vat|tax|gst|cgst|sgst|igst|"
                             r"taxable|net|gross|amount|total|value)\b", re.I)


class Gate:
    def __init__(self, library: Library, rulings: list[dict] | None = None):
        self.lib = library
        self.rulings = rulings or []
        self.opened: set[str] = set()
        self.plan: Plan | None = None
        self.verdicts: list[Verdict] = []
        self.refuted: set[tuple[int, str]] = set()
        self._gap_seen = False
        self._nudged: set = set()

    # ---- saving, so an interrupted audit keeps every finished line ----------------------------

    def state(self) -> dict:
        plan = self.plan and asdict(self.plan) | {"lines": [asdict(line) for line in self.plan.lines.values()]}
        return {"opened": sorted(self.opened), "plan": plan, "verdicts": [asdict(v) for v in self.verdicts],
                "refuted": sorted(self.refuted), "nudged": sorted(self._nudged), "gap_seen": self._gap_seen}

    def restore(self, saved: dict) -> None:
        if p := saved["plan"]:
            lines = {x["line_no"]: Line(**x | {"total": Decimal(x["total"])}) for x in p["lines"]}
            self.plan = Plan(p["invoice_id"], lines, Decimal(p["subtotal"]), Decimal(p["gap"]))
        self.verdicts = [Verdict(**v | {"amount": Decimal(v["amount"]), "facts": [Fact(**f) for f in v["facts"]]})
                         for v in saved["verdicts"]]
        self.opened, self._nudged = set(saved["opened"]), set(saved["nudged"])
        self.refuted, self._gap_seen = {tuple(x) for x in saved["refuted"]}, saved["gap_seen"]

    # ---- plan -------------------------------------------------------------------------------

    def set_plan(self, invoice_id: str, lines: list[dict], subtotal_quote: str) -> Plan:
        """Accept a plan only if its lines add up to the invoice, so no line can be skipped quietly."""
        inv = self._doc(invoice_id, ("invoice",), "invoice")
        if invoice_id not in self.opened:
            raise Rejected("unread", f"Open {invoice_id} before planning.")
        parsed: dict[int, Line] = {}
        used: list[str] = []
        self._row(inv, subtotal_quote, "subtotal")
        if not re.search(r"total|net|sum|due|taxable", subtotal_quote, re.I) or not inv.amounts(subtotal_quote):
            raise Rejected("plan", "subtotal_quote must be the invoice's own subtotal row, including its amount.")
        subtotal = inv.amounts(subtotal_quote)[-1]
        total_of = self._total_column(inv, [raw["quote"] for raw in lines], subtotal)
        for raw in lines:
            row = self._row(inv, raw["quote"], "line")
            here = sum(squash(raw["quote"]) in squash(r) for r in inv.rows)
            if total_of(raw["quote"]) is None or raw["line_no"] in parsed or used.count(squash(raw["quote"])) >= here:
                raise Rejected("plan", f"Line {raw['line_no']} is repeated or has no amount. Quote each row once, in full.")
            if squash(raw["item"]) not in squash(row):
                raise Rejected("plan", f"Item '{raw['item']}' is not in the row you quoted.")
            twins = [r for r in inv.rows_with(raw["item"]) if squash(r) != squash(row) and inv.amounts(r)]
            if twins and not re.search(r"\d", raw["item"]):
                raise Rejected("plan", f"Item '{raw['item']}' also fits \"{twins[0].strip()}\". Use more of the name.")
            is_fee = raw.get("kind") == "fee"
            if is_fee and any(d.mentions(raw["item"]) for d in self.lib.of_kind("delivery_note", "purchase_order")):
                raise Rejected("plan", f"'{raw['item']}' was ordered or delivered, so line {raw['line_no']} is goods, not a fee.")
            used.append(squash(raw["quote"]))
            parsed[raw["line_no"]] = Line(raw["line_no"], raw["item"], raw["quote"], raw.get("checks", []), total_of(raw["quote"]),
                                          is_fee)
        gap = subtotal - sum((l.total for l in parsed.values()), Decimal(0))
        if gap and not self._gap_seen:
            self._gap_seen = True
            raise Rejected("coverage", f"Your lines differ from the subtotal {subtotal} by {gap}. Re-read the invoice for a "
                                       "row you missed. If every row is there, submit the same plan again and the "
                                       "difference goes to the owner.")
        if self.verdicts:
            raise Rejected("plan", "Verdicts are already recorded, so the plan cannot change now.")
        self.plan = Plan(invoice_id, parsed, subtotal, gap)
        return self.plan

    def _total_column(self, inv: Document, quotes: list[str], subtotal: Decimal):
        """Which amount in each row is the line total. With tax columns it is not the last one, so use the one that adds up."""
        rows = [inv.amounts(q) for q in quotes]
        for back in range(1, max(map(len, rows), default=0) + 1):
            if all(len(r) >= back for r in rows) and sum(r[-back] for r in rows) == subtotal:
                return lambda q: inv.amounts(q)[-back]
        return lambda q: next(iter(inv.amounts(q)[-1:]), None)

    # ---- disputes ---------------------------------------------------------------------------

    def dispute(self, line_no: int, claim: str, facts: list[Fact]) -> Verdict:
        line = self._line(line_no)
        if claim not in CLAIMS:
            raise Rejected("claim", f"Unknown claim. Use one of: {', '.join(CLAIMS)}.")
        if (line_no, claim) in self.refuted:
            raise Rejected("refuted", "The reviewer refuted this with a quote. Clear the line or ask the owner.")
        if claim != "duplicate_billing" and (claim in FEE_CLAIMS) != line.is_fee:
            raise Rejected("claim", f"Line {line_no} is {'a fee' if line.is_fee else 'goods'}, so {claim} does not apply to it.")
        _, required, optional = CLAIMS[claim]
        got = self._facts(line, facts, required, optional)
        self._read_everything(line)
        self._no_conflict(line_no, claim)
        self._ruling_allows(line, claim, got)
        amount, working = getattr(self, f"_{claim}")(line, got)
        if amount <= 0:
            raise Rejected("arithmetic", f"There is nothing to dispute: {working}.")
        credited = self._credits(line, got)
        if credited:
            amount -= credited
            working += f", less {credited} already credited"
            if amount <= 0:
                raise Rejected("credited", f"A credit note already covers this in full: {working}. Clear the line and cite it.")
        amount = cents(amount)
        already = sum((v.amount for v in self.verdicts if v.line_no == line_no), Decimal(0))
        if already + amount > line.total:
            raise Rejected("arithmetic", f"Disputes on line {line_no} would exceed the line itself ({line.total}).")
        return Verdict(line_no, "dispute", claim, amount, working, facts)

    def accept(self, verdict: Verdict) -> None:
        self.verdicts.append(verdict)

    def _price_above_agreed(self, line: Line, f) -> tuple[Decimal, str]:
        qty, billed, agreed = self._goods(line, f)
        price = self._current_price(line, f["agreed_price"][0])
        short = self._prior(line.line_no, "short_delivery")
        if short:  # the missing units are already disputed at the full billed price
            qty = sum((x.number for x in short.facts if x.role == "received_qty"), Decimal(0))
        return (billed - price) * qty, f"({billed} - {price}) x {qty}"

    def _short_delivery(self, line: Line, f) -> tuple[Decimal, str]:
        qty, billed, _ = self._goods(line, f)
        got = self._received(line, f)
        over = self._prior(line.line_no, "price_above_agreed")
        if over:  # the price difference on every unit is already disputed
            billed = next(x.number for x in over.facts if x.role == "agreed_price")
        return (qty - got) * billed, f"({qty} billed - {got} received) x {billed}"

    def _duplicate_billing(self, line: Line, f) -> tuple[Decimal, str]:
        earlier, inv = f["earlier_total"][0], self.lib.get(self.plan.invoice_id)
        other = self.lib.get(earlier.doc_id)
        if other.id == inv.id:
            raise Rejected("evidence", "earlier_total must come from a different invoice.")
        shared = inv.order_refs & other.order_refs
        if not inv.order_refs or not other.order_refs:
            raise Rejected("evidence", f"{inv.id if other.order_refs else other.id} names no order, so nothing proves that both bill the "
                                       "same one. Ask the owner.")
        if not shared:
            raise Rejected("evidence", f"{inv.id} and {other.id} are for different orders, so this is a repeat purchase and "
                                       "not a duplicate.")
        if inv.effective and other.effective and other.effective > inv.effective:
            raise Rejected("evidence", f"{other.id} is newer than {inv.id}. Dispute the later invoice, not this one.")
        a, b = self._line_total(line, f), earlier.number
        if a != b:
            raise Rejected("arithmetic", f"The two lines are for different amounts ({a} and {b}).")
        return a, f"{a} already billed on {other.id} for {', '.join(sorted(shared))}"

    def _math_error(self, line: Line, f) -> tuple[Decimal, str]:
        qty, price, total = f["billed_qty"][0].number, f["billed_price"][0].number, self._line_total(line, f)
        self._columns(line, f)
        extra, rest = total - qty * price, [Decimal(n) for n in numbers(line.quote)]
        rest.remove(total)
        if any(cents(a * b) == total for i, a in enumerate(rest) for b in rest[i + 1:]):
            raise Rejected("arithmetic", "The row does add up. Read its columns again.")
        for used in (qty, price):
            if used in rest:
                rest.remove(used)
        if any(cents(extra) in (r, cents(qty * price * r / 100)) for r in rest):
            raise Rejected("arithmetic", f"The {cents(extra)} on top of {qty} x {price} is another column of the row, such as tax. Read the "
                                         "headings, or ask the owner.")
        if not self._heading(self.lib.get(self.plan.invoice_id)):
            raise Rejected("arithmetic", "This invoice has no headings that show which number is the quantity. Ask the owner.")
        return extra, f"{total} billed - {qty} x {price}"

    def _unagreed_fee(self, line: Line, f) -> tuple[Decimal, str]:
        quoted = " ".join(squash(x.quote) for x in f["terms"])
        for doc in self.lib.of_kind(*TERMS):
            for row in doc.rows_with(line.item):
                if squash(row) not in quoted:
                    raise Rejected("evidence", f"{doc.id} does mention this fee: \"{row.strip()}\". Deal with that row first.")
        if not re.search(r"\b(no|not|none|without|only)\b", quoted):
            raise Rejected("evidence", "The terms you quoted do not rule anything out. Quote the clause that excludes this fee, "
                                       "or ask the owner.")
        total = self._line_total(line, f)
        return total, f"{total} charged with no agreed basis"

    def _fee_above_cap(self, line: Line, f) -> tuple[Decimal, str]:
        limit, how = self._fee_allowance(f)
        total = self._line_total(line, f)
        return total - limit, f"{total} - {how}"

    def _missed_volume_discount(self, line: Line, f) -> tuple[Decimal, str]:
        qty, _, total = self._goods(line, f)
        need, pct = f["min_qty"][0].number, f["discount_percent"][0].number
        if qty < need:
            raise Rejected("arithmetic", f"{qty} is below the {need} needed for the discount.")
        return total * pct / 100, f"{total} x {pct}%"

    # ---- clearing a line needs proof too ----------------------------------------------------

    def clear(self, line_no: int, facts: list[Fact], ruling_id: int = 0) -> Verdict:
        """Paying is a decision as well, so a line is only cleared when the paperwork supports it."""
        line = self._line(line_no)
        if any(v.line_no == line_no for v in self.verdicts):
            raise Rejected("conflict", f"Line {line_no} already has a verdict.")
        self._read_everything(line)
        if ruling_id:
            return self._clear_by_ruling(line, facts, ruling_id)
        if not line.is_fee:
            got = self._facts(line, facts, GOODS | {"agreed_price", "received_qty"},
                              {"credited_amount", "min_qty"})
            qty, billed, _ = self._goods(line, got)
            agreed, received = self._current_price(line, got["agreed_price"][0]), self._received(line, got)
            self._no_duplicate(line)
            self._no_missed_discount(line, got, qty)
            owed = max(billed - agreed, Decimal(0)) * qty + max(qty - received, Decimal(0)) * billed
            credited = self._credits(line, got)
            if owed > credited:
                raise Rejected("arithmetic", f"This line is not clean: billed {qty} at {billed}, agreed {agreed}, received "
                                             f"{received}. Dispute it.")
            working = f"{qty} received, {billed} billed against {agreed} agreed"
            if credited:
                working += f", {credited} credited"
        else:
            got = self._facts(line, facts, {"line_total", "terms"}, {"cap_percent", "fee_limit"})
            quotes = squash(" ".join(x.quote for x in got["terms"]))
            if squash(line.item) not in quotes:
                raise Rejected("evidence", f"The terms you quoted do not mention '{line.item}'.")
            total = self._line_total(line, got)
            if "%" in quotes or money(quotes):
                limit, how = self._fee_allowance(got)
                if total > limit:
                    raise Rejected("arithmetic", f"{total} is above the limit of {how}. Dispute it as fee_above_cap.")
                working = f"{total} is within {how}"
            elif re.search(r"\b(no|not|without)\b", quotes):
                raise Rejected("evidence", "The clause you quoted restricts this fee. Dispute it or ask the owner.")
            else:
                working = "allowed by the contract"
            self._no_duplicate(line)
        return Verdict(line_no, "clear", "", Decimal(0), working, facts)

    def _clear_by_ruling(self, line: Line, facts: list[Fact], ruling_id: int) -> Verdict:
        rule = next((r for r in self.rulings if r["id"] == ruling_id), None)
        if not rule or squash(rule["item"]) != squash(line.item):
            raise Rejected("ruling", f"There is no owner ruling {ruling_id} for '{line.item}'.")
        role = "billed_price" if rule["claim"] == "price_above_agreed" else "line_total"
        need = GOODS | {"received_qty"} if role == "billed_price" else {"line_total"}
        got = self._facts(line, facts, need, {"terms", "agreed_price"})
        if role == "billed_price":
            qty, _, _ = self._goods(line, got)
            if self._received(line, got) < qty:
                raise Rejected("ruling", "The ruling covers the price, but the goods did not all arrive. Dispute the shortage.")
        else:
            self._line_total(line, got)
        self._no_duplicate(line)
        if got[role][0].number > Decimal(rule["limit"]):
            raise Rejected("ruling", f"The owner accepted up to {rule['limit']}, and this is {got[role][0].value}. Dispute it.")
        return Verdict(line.line_no, "clear", "", Decimal(0), f"owner accepted up to {rule['limit']}: {rule['reason']}", facts)

    def ask(self, line_no: int, question: str) -> Verdict:
        """The owner is asked about whatever part of the line is not disputed already."""
        line, mine = self._line(line_no), [v for v in self.verdicts if v.line_no == line_no]
        if any(v.kind != "dispute" for v in mine):
            raise Rejected("conflict", f"Line {line_no} already has a verdict.")
        return Verdict(line_no, "ask", amount=line.total - sum((v.amount for v in mine), Decimal(0)), note=question)

    def missing(self) -> list[int]:
        if not self.plan:
            raise Rejected("plan", "Set a plan first.")
        done = {v.line_no for v in self.verdicts}
        return [n for n in self.plan.lines if n not in done]

    def finish(self) -> None:
        """Check nothing was left out, including the undisputed part of a disputed line, which will be paid."""
        if left := self.missing():
            raise Rejected("coverage", f"These lines have no verdict yet: {left}.")
        for line in self.plan.lines.values():
            mine = [v for v in self.verdicts if v.line_no == line.line_no and v.kind == "dispute"]
            claims = {v.claim for v in mine}
            if any(v.kind == "ask" for v in self.verdicts if v.line_no == line.line_no):
                continue
            if line.is_fee or not claims & {"price_above_agreed", "short_delivery", "missed_volume_discount", "math_error"}:
                continue
            notes = [(d, r) for d in self.lib.of_kind("delivery_note") if self._same_order(d) is not False
                     for r in d.rows_with(line.item)]
            if not notes:
                rest = line.total - sum((v.amount for v in mine), Decimal(0))
                self.verdicts.append(Verdict(line.line_no, "ask", amount=rest,
                                             note=f"No delivery note shows that {line.item} arrived. Did it?"))
                continue
            if left := self._left_over(line, mine, notes):
                if line.line_no not in self._nudged:
                    self._nudged.add(line.line_no)
                    raise Rejected("coverage", f"Line {line.line_no} is also {left.claim}, by {left.facts[-1].doc_id}. Submit it. "
                                               f"What is already disputed is taken into account, so it adds {left.amount} = "
                                               f"{left.working}.")
                self.verdicts.append(Verdict(line.line_no, "ask", amount=left.amount,
                                             note=f"{CLAIMS[left.claim][0]}? {left.facts[-1].doc_id} suggests another {left.amount}: "
                                                  f"{left.working}. Should it be claimed too?"))
            elif "short_delivery" not in claims and line.line_no not in self._nudged and any(delivered(d, r) is None for d, r in notes):
                self._nudged.add(line.line_no)
                raise Rejected("coverage", f"Line {line.line_no}: a delivery note lists {line.item} without a clear quantity. Check "
                                           "whether it is also a short_delivery, then finish.")

    def _left_over(self, line: Line, mine: list[Verdict], notes) -> Verdict | None:
        """A second problem on a disputed line that the paperwork proves and the agent has not submitted."""
        claims, base = {v.claim for v in mine}, [x for x in mine[0].facts if x.role in GOODS]
        tries = []
        if "short_delivery" not in claims:
            tries.append(("short_delivery", [Fact("received_qty", d.id, r, str(delivered(d, r))) for d, r in notes
                                             if delivered(d, r) is not None]))
        if "price_above_agreed" not in claims:
            tries += [("price_above_agreed", [Fact("agreed_price", d.id, r, str(m))])
                      for d in self.lib.of_kind(*TERMS) for r in d.rows_with(line.item) for m in d.amounts(r)]
        for claim, facts in tries:
            try:
                return self.dispute(line.line_no, claim, base + facts)
            except Rejected:
                continue
        return None

    def totals(self) -> dict[str, Decimal]:
        """Three buckets that always add up to the invoice subtotal."""
        ask = sum((v.amount for v in self.verdicts if v.kind == "ask"), Decimal(0)) + self.plan.gap
        dispute = sum((v.amount for v in self.verdicts if v.kind == "dispute"), Decimal(0))
        return {"subtotal": self.plan.subtotal, "dispute": dispute, "ask": ask,
                "pay": self.plan.subtotal - dispute - ask}

    # ---- the checks -------------------------------------------------------------------------

    def _line(self, line_no: int) -> Line:
        if not self.plan:
            raise Rejected("plan", "Set a plan first.")
        if line_no not in self.plan.lines:
            raise Rejected("plan", f"Line {line_no} is not in your plan.")
        return self.plan.lines[line_no]

    def _doc(self, doc_id: str, kinds: tuple[str, ...], role: str) -> Document:
        doc = self.lib.get(doc_id)
        if not doc:
            raise Rejected("source", f"There is no document '{doc_id}'. The ids are: {', '.join(self.lib.docs)}.")
        if doc.kind not in kinds:
            raise Rejected("source", f"{role} must come from {' or '.join(kinds)}, and {doc_id} is a {doc.kind}.")
        return doc

    def _row(self, doc: Document, quote: str, role: str) -> str:
        """The single source row that contains the quote. A quote stitched from two rows matches nothing."""
        needle = squash(quote)
        whole = re.compile(rf"(?<![\w.,]){re.escape(needle)}(?![\w%]|[.,]\d)")  # "10" must not match inside "100"
        hits = [r for r in doc.rows if needle and whole.search(squash(r))]
        if len(needle) < 6 or not hits:
            raise Rejected("quote", f"The {role} quote is not in {doc.id}: \"{quote[:120]}\". Copy one row exactly.")
        return hits[0]

    def _facts(self, line: Line, facts: list[Fact], required: set[str], optional: set[str]) -> dict[str, list[Fact]]:
        got: dict[str, list[Fact]] = {}
        for f in facts:
            if f.role not in required | optional:
                raise Rejected("evidence", f"'{f.role}' does not belong here. Needed: {', '.join(sorted(required))}. "
                                           f"Allowed: {', '.join(sorted(optional)) or 'nothing else'}.")
            if f.role in got and f.role not in REPEATABLE:
                raise Rejected("evidence", f"'{f.role}' was given twice.")
            self._check_fact(line, f)
            if any(x.doc_id == f.doc_id and squash(x.quote) == squash(f.quote) for x in got.get(f.role, [])):
                raise Rejected("evidence", f"The same '{f.role}' quote was given twice.")
            got.setdefault(f.role, []).append(f)
        if lacking := required - set(got):
            raise Rejected("evidence", f"Missing evidence: {', '.join(sorted(lacking))}. If it does not exist, ask the owner.")
        return got

    def _check_fact(self, line: Line, f: Fact) -> None:
        kinds, style = ROLES[f.role]
        doc = self._doc(f.doc_id, kinds, f.role)
        if doc.id not in self.opened:
            raise Rejected("unread", f"You quoted {doc.id} without opening it.")
        row = self._row(doc, f.quote, f.role)
        if f.role in GOODS and doc.id != self.plan.invoice_id:
            raise Rejected("source", f"{f.role} must come from the invoice under review.")
        if f.role in GOODS and squash(line.quote) not in squash(row):
            raise Rejected("source", f"{f.role} is quoted from a different row than line {line.line_no}.")
        if f.role in NAMES_ITEM and squash(line.item) not in squash(f.quote):
            raise Rejected("evidence", f"The {f.role} quote does not name '{line.item}'. Quote the row that does, or ask the owner.")
        if style == "text":
            return
        try:
            value = f.number
        except InvalidOperation:
            raise Rejected("number", f"'{f.value}' is not a number.") from None
        found = [Decimal(n) for n in numbers(re.sub(r"\d+(?:\.\d+)?\s*%", " ", f.quote))]
        if style == "money":
            found = doc.amounts(f.quote)
        elif style == "percent":
            found = [Decimal(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*%", f.quote)]
        if value not in found:
            raise Rejected("number", f"{f.value} is not written as {style} in the {f.role} quote.")
        if f.role == "received_qty" and value != delivered(doc, row):
            raise Rejected("number", f"The delivered quantity in that row is {delivered(doc, row)}, not {f.value}.")

    def _goods(self, line: Line, f) -> tuple[Decimal, Decimal, Decimal]:
        qty, price, total = f["billed_qty"][0].number, f["billed_price"][0].number, self._line_total(line, f)
        self._columns(line, f)
        if cents(qty * price) != total:
            raise Rejected("arithmetic", f"{qty} x {price} is not {total}. Either you read the wrong columns, or this is a "
                                         "math_error.")
        return qty, price, total

    def _line_total(self, line: Line, f) -> Decimal:
        total = f["line_total"][0].number
        if total != line.total:
            raise Rejected("number", f"line_total for line {line.line_no} is {line.total}, not {total}.")
        return total

    @staticmethod
    def _heading(inv: Document) -> str | None:
        return next((r for r in inv.rows if re.search(r"\b(qty|quantity|hours|units)\b", r, re.I)
                     and re.search(r"\b(price|rate|cost)\b", r, re.I) and not money(r)), None)

    def _columns(self, line: Line, f) -> None:
        """Quantity and price multiply to the same total when swapped, so check them against the column headings."""
        inv = self.lib.get(self.plan.invoice_id)
        qty, price = f["billed_qty"][0].number, f["billed_price"][0].number
        header = self._heading(inv)
        if not header:
            return
        names = [m.lower() for m in _INVOICE_COLUMN.findall(header)]
        at_qty = next(i for i, n in enumerate(names) if n in ("qty", "quantity", "hours", "units"))
        at_price = next(i for i, n in enumerate(names) if n in ("price", "rate", "cost"))
        vals = [Decimal(n) for n in numbers(line.quote)][-len(names):]
        if len(vals) == len(names):
            fits = vals[at_qty] == qty and vals[at_price] == price
        else:  # an empty cell somewhere: the order is all that can be checked
            fits = qty in vals and price in vals and (qty == price or (vals.index(qty) < vals.index(price)) == (at_qty < at_price))
        if not fits:
            raise Rejected("number", "Quantity and unit price do not match the invoice's column headings.")

    def _current_price(self, line: Line, fact: Fact) -> Decimal:
        """Reject a price that was replaced, or had not started, on the invoice date."""
        cited, when = self.lib.get(fact.doc_id), self.lib.get(self.plan.invoice_id).effective
        priced = [d for d in self.lib.of_kind(*TERMS) if any(d.amounts(r) for r in d.rows_with(line.item))]
        if cited.kind == "purchase_order":
            if priced:
                raise Rejected("superseded", f"{priced[0].id} sets a price for this item, and it outranks a purchase order.")
            return fact.number
        for r in cited.rows_with(line.item):
            others = [m for m in cited.amounts(r) if m > fact.number]
            if others and squash(fact.quote) not in squash(r) and "%" not in r:
                raise Rejected("evidence", f"{cited.id} has another price for {line.item}: \"{r.strip()}\". If it does not say which one "
                                           "applies here, ask the owner.")
        if when and cited.effective and cited.effective > when:
            raise Rejected("superseded", f"{cited.id} only starts on {cited.effective}, after this invoice ({when}).")
        for d in priced:
            if d.id == cited.id or any(fact.number in d.amounts(r) for r in d.rows_with(line.item)):
                continue
            if not (when and cited.effective and d.effective):
                raise Rejected("superseded", f"{d.id} has a different price for {line.item}, and the dates do not show which one applies. "
                                             "Ask the owner.")
            if cited.effective < d.effective <= when:
                raise Rejected("superseded", f"{d.id} replaced that price on {d.effective}. Use it instead.")
        return fact.number

    def _same_order(self, doc: Document) -> bool | None:
        """None when one of the two papers names no order."""
        ours = self.lib.get(self.plan.invoice_id).order_refs
        return bool(ours & doc.order_refs) if ours and doc.order_refs else None

    def _received(self, line: Line, f) -> Decimal:
        """Every delivery note for this order that lists the item has to be counted, and every unit only once."""
        cited = {x.doc_id for x in f["received_qty"]}
        for x in cited:
            if self._same_order(self.lib.get(x)) is False:
                raise Rejected("evidence", f"{x} is for a different order.")
        got = sum((x.number for x in f["received_qty"]), Decimal(0))
        for d in self.lib.of_kind("delivery_note"):
            same = self._same_order(d)
            if d.id in cited or same is False or not d.mentions(line.item):
                continue
            if same:
                raise Rejected("evidence", f"{d.id} also delivered {line.item} for this order. Count it too.")
            if got < f["billed_qty"][0].number:
                raise Rejected("evidence", f"{d.id} also lists {line.item}, and does not say for which order. Count it if it belongs to this "
                                           "one. If the paperwork does not show that, ask the owner.")
        return max(got - self._units_used(line), Decimal(0))

    def _units_used(self, line: Line) -> Decimal:
        """Units of the same item that another line of this invoice has already been matched with."""
        used = Decimal(0)
        for other in self.plan.lines.values():
            mine = [v for v in self.verdicts if v.line_no == other.line_no and v.kind != "ask"]
            if other.line_no == line.line_no or squash(other.item) != squash(line.item) or not mine:
                continue
            short = next((v for v in mine if v.claim == "short_delivery"), None)
            role = "received_qty" if short else "billed_qty"
            used += sum((x.number for x in (short or mine[0]).facts if x.role == role), Decimal(0))
        return used

    def _credits(self, line: Line, f) -> Decimal:
        cited = {x.doc_id for x in f.get("credited_amount", [])}
        for d in self.lib.of_kind("credit_note"):
            relevant = d.mentions(self.plan.invoice_id) and d.mentions(line.item)
            if relevant and d.id not in cited:
                raise Rejected("credited", f"{d.id} already credits {line.item} on this invoice. Cite it as credited_amount.")
            if not relevant and d.id in cited:
                raise Rejected("evidence", f"{d.id} does not credit {line.item} on this invoice.")
            if d.mentions(line.item) and not any(d.mentions(i.id) for i in self.lib.of_kind("invoice")):
                raise Rejected("credited", f"{d.id} credits {line.item} without naming an invoice on file. Ask the owner what it is for.")
        return sum((x.number for x in f.get("credited_amount", [])), Decimal(0))

    def _fee_allowance(self, f) -> tuple[Decimal, str]:
        if "fee_limit" in f:
            return f["fee_limit"][0].number, f"{f['fee_limit'][0].number} allowed"
        if "cap_percent" not in f:
            raise Rejected("evidence", "Quote the limit as fee_limit (an amount) or cap_percent (a share of the goods value).")
        goods = sum((l.total for l in self.plan.lines.values() if not l.is_fee), Decimal(0))
        pct = f["cap_percent"][0].number
        return cents(goods * pct / 100), f"{pct}% of {goods} goods"

    def _read_everything(self, line: Line) -> None:
        """The agent must have opened every document that could prove it wrong."""
        unread = [d.id for d in self.lib.docs.values()
                  if d.id not in self.opened and (d.mentions(line.item) or d.mentions(self.plan.invoice_id))]
        if unread:
            raise Rejected("unread", f"These mention {line.item} or this invoice and you have not opened them: "
                                     f"{', '.join(unread)}.")

    def _no_conflict(self, line_no: int, claim: str) -> None:
        whole = {"duplicate_billing", "math_error", "unagreed_fee", "fee_above_cap"}
        for v in self.verdicts:
            if v.line_no == line_no and (v.kind != "dispute" or v.claim == claim or {v.claim, claim} & whole):
                raise Rejected("conflict", f"Line {line_no} already has a verdict that this would double count.")

    def _prior(self, line_no: int, claim: str) -> Verdict | None:
        return next((v for v in self.verdicts if v.line_no == line_no and v.claim == claim), None)

    def _no_duplicate(self, line: Line) -> None:
        inv = self.lib.get(self.plan.invoice_id)
        for d in self.lib.of_kind("invoice"):
            older = not (d.effective and inv.effective) or d.effective <= inv.effective
            if d.id != inv.id and older and d.order_refs & inv.order_refs:
                if any(line.total in d.amounts(r) for r in d.rows_with(line.item)):
                    raise Rejected("evidence", f"{d.id} already billed {line.item} for the same order and amount.")

    def _no_missed_discount(self, line: Line, f, qty: Decimal) -> None:
        for d in self.lib.of_kind(*TERMS):
            for row in d.rows_with(line.item):
                need = f["min_qty"][0] if "min_qty" in f else None
                if "%" in row and not (need and squash(need.quote) in squash(row) and qty < need.number):
                    raise Rejected("evidence", f"{d.id} offers a discount: \"{row.strip()}\". Claim it, or cite min_qty to show "
                                               "that this order is too small.")

    def _ruling_allows(self, line: Line, claim: str, f) -> None:
        for r in self.rulings:
            if r["claim"] == claim and squash(r["item"]) == squash(line.item):
                billed = f["billed_price" if claim == "price_above_agreed" else "line_total"][0].number
                if billed <= Decimal(r["limit"]):
                    raise Rejected("ruling", f"The owner already accepted this up to {r['limit']} (ruling {r['id']}: "
                                             f"{r['reason']}). Clear the line with that ruling_id.")
