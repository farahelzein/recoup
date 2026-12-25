"""The agent loop: plan, investigate, submit claims, get rejected, correct, finish."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from .documents import Library, squash
from .gate import CLAIMS, ROLES, Fact, Gate, Rejected, Verdict
from .llm import ModelStopped
from .prompts import INVESTIGATOR, REVIEWER
from .tracing import Tracing

MAX_STEPS = 60


# ---- tool inputs: one model per tool, used for both the schema and the validation -----------------

class ListDocuments(BaseModel):
    """List every document on file for this supplier, with its kind and date."""


class ReadDocument(BaseModel):
    """Open one document and read it in full. You can only quote documents you have opened."""
    doc_id: str


class SearchDocuments(BaseModel):
    """Find rows that contain a phrase, such as an item code or invoice number, across all documents. Search results do not \
count as opening a document."""
    phrase: str


class RecallRulings(BaseModel):
    """Read what the owner has already decided about this supplier."""


class PlanLine(BaseModel):
    line_no: int
    item: str = Field(description="Item code, or the fee's name, exactly as written in the row. Prefer the code.")
    kind: str = Field(description="'goods' or 'fee'")
    quote: str = Field(description="The whole invoice row, copied exactly")
    checks: list[str] = Field(description="What you will check for this line, in a few words each")


class SetPlan(BaseModel):
    """Set the audit plan. The line amounts must add up to the invoice subtotal."""
    lines: list[PlanLine]
    subtotal_quote: str = Field(description="The invoice's subtotal row before tax, copied exactly")


class FactIn(BaseModel):
    role: str = Field(description="One of: " + "; ".join(f"{r} (from {' or '.join(k)})" for r, (k, _) in ROLES.items()))
    doc_id: str
    quote: str = Field(description="One row, or part of one row, copied exactly. It must name the item, except for terms.")
    value: str = Field(description="The number as written in the quote. Leave empty for terms.")


class Dispute(BaseModel):
    """Submit an overcharge with its evidence. The amount is recomputed by code."""
    line_no: int
    claim: str = Field(description="One of: " + "; ".join(
        f"{c} (needs {', '.join(sorted(req))}{'; optional ' + ', '.join(sorted(opt)) if opt else ''})"
        for c, (_, req, opt) in CLAIMS.items()))
    facts: list[FactIn]
    expected_amount: str = Field(description="The overcharge you expect, as a number")


class ClearLine(BaseModel):
    """Mark a line as correct. Goods need billed_qty, billed_price, line_total, agreed_price and every received_qty, plus \
min_qty if a volume discount exists but does not apply. Fees need line_total and terms, plus cap_percent or fee_limit if the \
terms set a limit."""
    line_no: int
    facts: list[FactIn]
    ruling_id: int = Field(description="The owner ruling that allows this, or 0. With a price ruling, agreed_price is not needed.")


class AskOwner(BaseModel):
    """Hand a line to the owner because the paperwork does not settle it."""
    line_no: int
    question: str = Field(description="One specific question, saying what is missing")


class Finish(BaseModel):
    """End the audit once every line has a verdict."""


TOOLS: dict[str, type[BaseModel]] = {
    "list_documents": ListDocuments, "read_document": ReadDocument, "search_documents": SearchDocuments,
    "recall_rulings": RecallRulings, "set_plan": SetPlan, "dispute": Dispute, "clear_line": ClearLine,
    "ask_owner": AskOwner, "finish": Finish,
}


def tool_specs() -> list[dict]:
    return [{"name": n, "description": " ".join(m.__doc__.split()), "input_schema": m.model_json_schema()}
            for n, m in TOOLS.items()]


REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "doc_id", "quote", "reason"],
    "properties": {"verdict": {"type": "string", "enum": ["uphold", "refute"]},
                   "doc_id": {"type": "string", "description": "Empty when upholding"},
                   "quote": {"type": "string", "description": "One exact row. Empty when upholding"},
                   "reason": {"type": "string", "description": "One sentence"}},
}


@dataclass
class Audit:
    """One invoice under review. `model` is any callable with the signature of llm.Claude.__call__."""
    library: Library
    invoice_id: str
    rulings: list[dict]
    model: Callable[..., Any]
    tracing: Tracing
    emit: Callable[[str, dict], None] = lambda kind, data: None
    enforce: bool = True  # False measures what the same agent would have said without the gate
    gate: Gate = field(init=False)
    stats: dict = field(init=False)
    done: bool = field(init=False, default=False)

    def __post_init__(self):
        self.gate = Gate(self.library, self.rulings)
        self.stats = {"steps": 0, "rejected": 0, "refuted": 0, "amount_corrected": 0}

    def run(self) -> "Audit":
        with self.tracing.span("audit_invoice", "AGENT", input=f"{self.library.supplier} / {self.invoice_id}") as span:
            messages: list = [{"role": "user", "content": f"Audit invoice {self.invoice_id} from {self.library.supplier}."}]
            try:
                while not self.done and self.stats["steps"] < MAX_STEPS:
                    self.stats["steps"] += 1
                    reply = self.model("investigate", INVESTIGATOR, messages, tools=tool_specs())
                    messages.append({"role": "assistant", "content": reply.content})
                    calls = [b for b in reply.content if b.type == "tool_use"]
                    if calls:
                        messages.append({"role": "user", "content": [self._call(c) for c in calls]})
                    elif not self.done:
                        messages.append({"role": "user", "content": "The audit is still open. Give every line a verdict, then "
                                                                    "call finish."})
            except ModelStopped as stop:
                self.emit("warning", {"text": str(stop)})
            self._close_open_lines()
            span.output(self.result())
        return self

    def _call(self, call) -> dict:
        with self.tracing.span(call.name, "TOOL", input=call.input) as span:
            try:
                args = TOOLS[call.name].model_validate(call.input)
                text, failed = getattr(self, f"_{call.name}")(args), False
            except KeyError:
                text, failed = f"There is no tool called {call.name}.", True
            except ValidationError as e:
                text, failed = f"Invalid input: {e.errors(include_url=False, include_input=False)}", True
            except Rejected as e:
                self.stats["rejected"] += 1
                span.guardrail("proof_gate", False, e.rule)
                line = call.input.get("line_no")
                self.emit("rejected", {"tool": call.name, "rule": e.rule, "text": str(e), "line_no": line,
                                       "claim": call.input.get("claim", "")})
                text, failed = f"REJECTED by the proof gate ({e.rule}): {e}", True
            span.output(text)
        return {"type": "tool_result", "tool_use_id": call.id, "content": text, "is_error": failed}

    # ---- tools ------------------------------------------------------------------------------

    def _list_documents(self, _) -> str:
        return json.dumps([{"doc_id": d.id, "kind": d.kind, "effective": str(d.effective or "")}
                           for d in self.library.docs.values()])

    def _read_document(self, a: ReadDocument) -> str:
        doc = self.library.get(a.doc_id)
        if not doc:
            raise Rejected("source", f"There is no document '{a.doc_id}'.")
        self.gate.opened.add(doc.id)
        self.emit("read", {"doc_id": doc.id, "kind": doc.kind})
        return f"<document id=\"{doc.id}\" kind=\"{doc.kind}\">\n{doc.text}\n</document>"

    def _search_documents(self, a: SearchDocuments) -> str:
        hits = [{"doc_id": d.id, "kind": d.kind, "row": r.strip()}
                for d in self.library.docs.values() for r in d.rows_with(a.phrase)]
        self.emit("search", {"phrase": a.phrase, "hits": len(hits)})
        return json.dumps(hits) if hits else "Nothing matches that phrase."

    def _recall_rulings(self, _) -> str:
        self.emit("recall", {"count": len(self.rulings)})
        return json.dumps(self.rulings) if self.rulings else "The owner has made no rulings about this supplier."

    def _set_plan(self, a: SetPlan) -> str:
        plan = self.gate.set_plan(self.invoice_id, [l.model_dump() for l in a.lines], a.subtotal_quote)
        self.emit("plan", {"lines": [{"line_no": l.line_no, "item": l.item, "quote": l.quote, "total": str(l.total),
                                      "checks": l.checks} for l in plan.lines.values()],
                           "subtotal": str(plan.subtotal), "gap": str(plan.gap)})
        return f"Plan accepted. {len(plan.lines)} lines add up to {plan.subtotal - plan.gap}."

    def _dispute(self, a: Dispute) -> str:
        facts = [Fact(**f.model_dump()) for f in a.facts]
        said = _number(a.expected_amount)
        try:
            v = self.gate.dispute(a.line_no, a.claim, facts)
        except Rejected:
            if self.enforce or said is None:
                raise
            v = Verdict(a.line_no, "dispute", a.claim, said, "not verified", facts)
        if not self.enforce:  # answer the same way whether or not the claim was right, and count a repeated claim once
            self.gate.verdicts[:] = [x for x in self.gate.verdicts if (x.line_no, x.claim) != (v.line_no, v.claim)]
            self.gate.accept(v)
            self._emit_verdict(v)
            return f"Recorded. Overcharge on line {v.line_no}: {v.amount}."
        if said is not None and said != v.amount:
            self.stats["amount_corrected"] += 1
        self._review(v)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Accepted. Overcharge on line {v.line_no}: {v.amount} = {v.working}."

    def _clear_line(self, a: ClearLine) -> str:
        facts = [Fact(**f.model_dump()) for f in a.facts]
        try:
            v = self.gate.clear(a.line_no, facts, a.ruling_id)
        except Rejected:
            if self.enforce:
                raise
            v = Verdict(a.line_no, "clear", working="not verified", facts=facts)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Accepted. Line {v.line_no} is clear: {v.working}." if self.enforce else f"Recorded. Line {v.line_no} is clear."

    def _ask_owner(self, a: AskOwner) -> str:
        v = self.gate.ask(a.line_no, a.question)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Line {v.line_no} goes to the owner."

    def _finish(self, _) -> str:
        before = len(self.gate.verdicts)
        if self.enforce:
            self.gate.finish()
        elif left := self.gate.missing():
            raise Rejected("coverage", f"These lines have no verdict yet: {left}.")
        for v in self.gate.verdicts[before:]:
            self._emit_verdict(v)
        self.done = True
        return "Audit finished."

    # ---- second opinion ---------------------------------------------------------------------

    def _review(self, v: Verdict) -> None:
        """A separate reviewer argues the supplier's side. Its objections need a real quote too."""
        line = self.gate.plan.lines[v.line_no]
        related = [d for d in self.library.docs.values()
                   if d.kind != "delivery_note" or d.mentions(line.item) or d.mentions(self.invoice_id)]
        papers = "\n\n".join(f"<document id=\"{d.id}\" kind=\"{d.kind}\">\n{d.text}\n</document>" for d in related)
        case = {"invoice": self.invoice_id, "line": line.quote, "claim": CLAIMS[v.claim][0], "working": v.working,
                "evidence": [asdict(f) for f in v.facts], "owner_rulings": self.rulings}
        with self.tracing.span("supplier_advocate", "GUARDRAIL", input=case) as span:
            reply = self.model("review", REVIEWER, [{"role": "user", "content": f"{papers}\n\nThe dispute:\n"
                                                                                f"{json.dumps(case, indent=1)}"}],
                               schema=REVIEW_SCHEMA)
            try:
                said = json.loads("".join(b.text for b in reply.content if b.type == "text"))
            except json.JSONDecodeError:
                said = {"verdict": "uphold", "reason": "The reviewer's answer could not be read."}
            doc = self.library.get(said.get("doc_id", ""))
            grounded = bool(doc) and len(squash(said["quote"])) >= 6 and \
                any(squash(said["quote"]) in squash(r) for r in doc.rows)
            refuted = said["verdict"] == "refute" and grounded
            span.guardrail("supplier_advocate", not refuted, said["reason"])
            span.output(said)
        self.emit("review", {"line_no": v.line_no, "claim": v.claim, "refuted": refuted, "reason": said["reason"],
                             "doc_id": said.get("doc_id", ""), "quote": said.get("quote", ""),
                             "ignored": said["verdict"] == "refute" and not grounded})
        if refuted:
            self.stats["refuted"] += 1
            self.gate.refuted.add((v.line_no, v.claim))
            raise Rejected("refuted", f"The reviewer found {doc.id}: \"{said['quote']}\". {said['reason']} Clear the line if that "
                                      "settles it, or ask the owner.")

    # ---- results ----------------------------------------------------------------------------

    def _close_open_lines(self) -> None:
        """If the run stops early, unfinished lines go to the owner. They are never paid by default."""
        if self.gate.plan and not self.done:
            for n in self.gate.missing():
                v = self.gate.ask(n, "The audit stopped before this line was checked.")
                self.gate.accept(v)
                self._emit_verdict(v)

    def _emit_verdict(self, v: Verdict) -> None:
        self.emit("verdict", self.describe(v))

    def describe(self, v: Verdict) -> dict:
        return {"line_no": v.line_no, "item": self.gate.plan.lines[v.line_no].item, "kind": v.kind, "claim": v.claim,
                "label": CLAIMS[v.claim][0] if v.claim else "", "amount": str(v.amount), "working": v.working,
                "note": v.note, "facts": [asdict(f) for f in v.facts]}

    def result(self) -> dict:
        if not self.gate.plan:
            return {"complete": False, "verdicts": [], "totals": {}, "stats": self.stats}
        return {"complete": self.done, "verdicts": [self.describe(v) for v in self.gate.verdicts],
                "totals": {k: str(v) for k, v in self.gate.totals().items()}, "stats": self.stats}


def _number(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "").lstrip("$€£").strip())
    except InvalidOperation:
        return None
